from __future__ import annotations

import asyncio
import contextlib
import re
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.runner.agy_process import DEFAULT_PRESENCE_DIR, AgyProcess
from app.runner.conversations import ConversationStore
from app.runner.models import JobCreate, JobInfo, StreamEvent
from app.security import resolve_safe_path

DEFAULT_STATE_DIR = Path("~/.local/state/mewtwo/jobs")
DEFAULT_NOTIFY_BIN = Path("~/.local/bin/notify-telegram")
TERMINAL_STATUSES = frozenset({"completed", "error", "cancelled"})
_SAFE_JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")


class ConversationBusyError(RuntimeError):
    """Raised when attempting to start a turn on a conversation that already has a running job."""


@dataclass
class _JobRecord:
    info: JobInfo
    process: AgyProcess
    jsonl_path: Path
    events: list[StreamEvent] = field(default_factory=list)
    subscribers: set[asyncio.Queue[StreamEvent | None]] = field(default_factory=set)
    task: asyncio.Task[None] | None = None
    cancelled: bool = False


class JobManager:
    """Manages decoupled `agy` stream-json jobs, replay buffers, and notifications."""

    def __init__(
        self,
        *,
        base_dir: Path | None = None,
        allowed_exact_dirs: Sequence[Path] = (),
        state_dir: Path | None = None,
        presence_dir: Path | None = None,
        agy_cmd: Sequence[str] = ("agy",),
        notify_cmd: Sequence[str] | None = None,
    ) -> None:
        self.base_dir = (base_dir or Path("/home/yg")).expanduser().resolve()
        self.allowed_exact_dirs: tuple[Path, ...] = tuple(
            p.expanduser().resolve() for p in allowed_exact_dirs
        )
        self.state_dir = (state_dir or DEFAULT_STATE_DIR).expanduser()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.presence_dir = (presence_dir or DEFAULT_PRESENCE_DIR).expanduser()
        self.agy_cmd = tuple(agy_cmd)
        if notify_cmd is not None:
            self.notify_cmd = tuple(notify_cmd)
        else:
            self.notify_cmd = (str(DEFAULT_NOTIFY_BIN.expanduser()),)

        self._jobs: dict[str, _JobRecord] = {}
        self._background_tasks: set[asyncio.Task[None]] = set()

    def _emit_event(self, record: _JobRecord, fields: dict[str, Any]) -> StreamEvent:
        seq = record.info.last_seq + 1
        record.info.last_seq = seq
        event = StreamEvent(
            seq=seq,
            job_id=record.info.job_id,
            timestamp=time.time(),
            **fields,
        )
        record.events.append(event)

        with record.jsonl_path.open("a", encoding="utf-8") as fh:
            fh.write(event.model_dump_json(exclude_none=True) + "\n")
            fh.flush()

        for queue in list(record.subscribers):
            queue.put_nowait(event)

        return event

    def _resolve_workspace(self, workspace: str) -> Path:
        try:
            return resolve_safe_path(self.base_dir, workspace)
        except PermissionError:
            if "\x00" in workspace or not self.allowed_exact_dirs:
                raise
            candidate = (self.base_dir / workspace).resolve()
            if candidate in self.allowed_exact_dirs:
                return candidate
            raise

    async def start_job(self, job_create: JobCreate) -> JobInfo:
        """Validate workspace & locks, spawn `AgyProcess`, and run it decoupled."""
        workspace_path = self._resolve_workspace(job_create.workspace)
        if not workspace_path.is_dir():
            raise NotADirectoryError(f"Workspace no existe o no es un directorio: {workspace_path}")

        if job_create.conversation_id:
            for existing in self._jobs.values():
                if (
                    existing.info.conversation_id == job_create.conversation_id
                    and existing.info.status not in TERMINAL_STATUSES
                ):
                    raise ConversationBusyError(
                        f"La conversación '{job_create.conversation_id}' ya tiene un job activo "
                        f"({existing.info.job_id})."
                    )

        job_id = uuid.uuid4().hex
        if not _SAFE_JOB_ID_RE.fullmatch(job_id):
            raise KeyError(f"Job '{job_id}' no encontrado")

        now = time.time()
        info = JobInfo(
            job_id=job_id,
            status="pending",
            prompt=job_create.prompt,
            workspace=str(workspace_path),
            conversation_id=job_create.conversation_id,
            model=job_create.model,
            effort=job_create.effort,
            notify_on_finish=job_create.notify_on_finish,
            created_at=now,
        )

        process = AgyProcess(
            prompt=job_create.prompt,
            workspace=workspace_path,
            conversation_id=job_create.conversation_id,
            model=job_create.model,
            effort=job_create.effort,
            agy_cmd=self.agy_cmd,
            presence_dir=self.presence_dir,
        )
        jsonl_path = self.state_dir / f"{job_id}.jsonl"
        record = _JobRecord(info=info, process=process, jsonl_path=jsonl_path)
        self._jobs[job_id] = record

        try:
            await process.start()
        except BaseException:
            self._jobs.pop(job_id, None)
            await process.cancel()
            raise

        if record.cancelled:
            await process.cancel()
            if process.proc is not None:
                info.exit_code = process.proc.returncode
            info.finished_at = time.time()
            info.status = "cancelled"
            self._emit_event(
                record,
                {
                    "event": "status",
                    "status": "cancelled",
                    "conversation_id": info.conversation_id,
                },
            )
            return record.info.model_copy()

        info.status = "running"
        info.started_at = time.time()

        self._emit_event(
            record,
            {
                "event": "status",
                "status": "running",
                "conversation_id": info.conversation_id,
            },
        )
        record.task = asyncio.create_task(self._run_job(record))
        return record.info.model_copy()

    async def _run_job(self, record: _JobRecord) -> None:
        last_result_status: str | None = None
        last_result_error: str | None = None

        try:
            async for parsed in record.process.iter_events():
                conv_id = parsed.get("conversation_id")
                if conv_id and not record.info.conversation_id:
                    record.info.conversation_id = conv_id
                    try:
                        ConversationStore().upsert(
                            conv_id,
                            workspace=str(record.info.workspace),
                        )
                    except ValueError:
                        pass

                if parsed.get("event") == "result":
                    last_result_status = parsed.get("status")
                    last_result_error = parsed.get("error")

                self._emit_event(record, parsed)

            rc = await record.process.wait()
            record.info.exit_code = rc
            record.info.finished_at = time.time()

            if record.cancelled:
                record.info.status = "cancelled"
                self._emit_event(
                    record,
                    {
                        "event": "status",
                        "status": "cancelled",
                        "conversation_id": record.info.conversation_id,
                    },
                )
            elif rc != 0 or last_result_status == "ERROR":
                stderr_tail = "\n".join(record.process.stderr_lines[-5:]).strip()
                err_msg = (
                    last_result_error
                    or stderr_tail
                    or f"agy finalizó con código de salida {rc}"
                )
                record.info.status = "error"
                record.info.error = err_msg
                self._emit_event(
                    record,
                    {
                        "event": "status",
                        "status": "error",
                        "error": err_msg,
                        "conversation_id": record.info.conversation_id,
                    },
                )
            else:
                record.info.status = "completed"
                self._emit_event(
                    record,
                    {
                        "event": "status",
                        "status": "completed",
                        "conversation_id": record.info.conversation_id,
                    },
                )
        except asyncio.CancelledError:
            await record.process.cancel()
            if record.process.proc is not None:
                record.info.exit_code = record.process.proc.returncode
            record.info.finished_at = time.time()
            record.info.status = "cancelled"
            self._emit_event(
                record,
                {
                    "event": "status",
                    "status": "cancelled",
                    "conversation_id": record.info.conversation_id,
                },
            )
            raise
        except Exception as exc:  # noqa: BLE001
            await record.process.cancel()
            if record.process.proc is not None:
                record.info.exit_code = record.process.proc.returncode
            record.info.finished_at = time.time()
            record.info.status = "cancelled" if record.cancelled else "error"
            record.info.error = str(exc)
            self._emit_event(
                record,
                {
                    "event": "status",
                    "status": record.info.status,
                    "error": str(exc),
                    "conversation_id": record.info.conversation_id,
                },
            )
        finally:
            active_subscribers = len(record.subscribers)
            for queue in list(record.subscribers):
                queue.put_nowait(None)

            if record.info.status in ("completed", "error") and (
                record.info.notify_on_finish or active_subscribers == 0
            ):
                await self._notify_telegram(record.info)

    async def _notify_telegram(self, info: JobInfo) -> None:
        """Invoke `notify-telegram` non-blocking when a job completes without clients."""
        status_label = "completado" if info.status == "completed" else "con error"
        prompt_preview = info.prompt.strip().replace("\n", " ")[:80]
        msg = f"🤖 Mewtwo job `{info.job_id[:8]}` {status_label}: {prompt_preview}"
        if info.error:
            msg += f"\nError: {info.error[:200]}"

        try:
            proc = await asyncio.create_subprocess_exec(
                *self.notify_cmd,
                msg,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                start_new_session=True,
            )
        except FileNotFoundError:
            return

        reap_task = asyncio.create_task(self._reap_subprocess(proc))
        self._background_tasks.add(reap_task)
        reap_task.add_done_callback(self._background_tasks.discard)

    @staticmethod
    async def _reap_subprocess(proc: asyncio.subprocess.Process) -> None:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(), timeout=30.0)

    def get_job(self, job_id: str) -> JobInfo:
        """Return a snapshot of `job_id`."""
        record = self._jobs.get(job_id)
        if record is None:
            raise KeyError(f"Job '{job_id}' no encontrado")
        return record.info.model_copy()

    def list_jobs(self) -> list[JobInfo]:
        """Return snapshots of all known jobs."""
        return [rec.info.model_copy() for rec in self._jobs.values()]

    def subscriber_count(self, job_id: str) -> int:
        """Return the number of active subscribers for `job_id`."""
        record = self._jobs.get(job_id)
        if record is None:
            raise KeyError(f"Job '{job_id}' no encontrado")
        return len(record.subscribers)

    def get_events_since(self, job_id: str, last_seq: int = 0) -> list[StreamEvent]:
        """Return all persisted/buffered events for `job_id` with `seq > last_seq`."""
        record = self._jobs.get(job_id)
        if record is not None:
            return [ev for ev in record.events if ev.seq > last_seq]

        if not _SAFE_JOB_ID_RE.fullmatch(job_id):
            raise KeyError(f"Job '{job_id}' no encontrado")

        jsonl_path = self.state_dir / f"{job_id}.jsonl"
        if not jsonl_path.is_file():
            raise KeyError(f"Job '{job_id}' no encontrado")

        events: list[StreamEvent] = []
        with jsonl_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                stripped = line.strip()
                if not stripped:
                    continue
                ev = StreamEvent.model_validate_json(stripped)
                if ev.seq > last_seq:
                    events.append(ev)
        return events

    def subscribe(
        self, job_id: str, last_seq: int = 0
    ) -> tuple[list[StreamEvent], asyncio.Queue[StreamEvent | None]]:
        """Atomically replay missed events (`seq > last_seq`) and subscribe to live ones."""
        record = self._jobs.get(job_id)
        if record is None:
            raise KeyError(f"Job '{job_id}' no encontrado")

        missed = [ev for ev in record.events if ev.seq > last_seq]
        queue: asyncio.Queue[StreamEvent | None] = asyncio.Queue()
        if record.info.status in TERMINAL_STATUSES:
            queue.put_nowait(None)
        else:
            record.subscribers.add(queue)
        return missed, queue

    def unsubscribe(
        self, job_id: str, queue: asyncio.Queue[StreamEvent | None]
    ) -> None:
        """Detach a subscriber queue without affecting the running `agy` process."""
        record = self._jobs.get(job_id)
        if record is not None:
            record.subscribers.discard(queue)

    def request_cancel(self, job_id: str) -> asyncio.Task[None] | None:
        """Schedule `cancel_job(job_id)` in a tracked background task and return immediately."""
        record = self._jobs.get(job_id)
        if record is None:
            raise KeyError(f"Job '{job_id}' no encontrado")
        if record.info.status in TERMINAL_STATUSES or record.cancelled:
            return None

        record.cancelled = True

        async def _run_cancel() -> None:
            with contextlib.suppress(KeyError):
                await self.cancel_job(job_id)

        task = asyncio.create_task(_run_cancel())
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    async def cancel_job(self, job_id: str) -> JobInfo:
        """Explicitly cancel a running job and terminate its process group."""
        record = self._jobs.get(job_id)
        if record is None:
            raise KeyError(f"Job '{job_id}' no encontrado")

        if record.info.status in TERMINAL_STATUSES:
            return record.info.model_copy()

        record.cancelled = True
        await record.process.cancel()
        if record.task is not None:
            await record.task
        return record.info.model_copy()

    async def shutdown(self) -> None:
        """Cancel active jobs and wait for background reaper tasks on server shutdown."""
        for job_id, record in list(self._jobs.items()):
            if record.info.status not in TERMINAL_STATUSES:
                with contextlib.suppress(Exception):
                    await self.cancel_job(job_id)

        if self._background_tasks:
            await asyncio.gather(*list(self._background_tasks), return_exceptions=True)
