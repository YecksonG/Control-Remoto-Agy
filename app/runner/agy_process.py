from __future__ import annotations

import asyncio
import errno
import fcntl
import json
import os
import signal
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

from app.runner.models import normalize_model_and_effort

STREAM_READER_LIMIT = 16 * 1024 * 1024  # 16 MB per NDJSON line
DEFAULT_PRESENCE_DIR = Path("~/.gemini/antigravity-cli/presence")


class GhosttyLockError(RuntimeError):
    """Raised when a conversation is actively locked by Ghostty or another CLI process."""


def check_conversation_lock(
    conversation_id: str,
    presence_dir: Path | None = None,
) -> None:
    """Check whether `conversation_id` is actively locked in `presence_dir`.

    Stale 0-byte `.lock` files left behind by terminated CLI sessions are
    ignored; only files with an active `flock` held by another process raise
    `GhosttyLockError`.
    """
    if not conversation_id:
        return
    if any(bad in conversation_id for bad in ("/", "\\", "..", "\x00")):
        raise ValueError(f"conversation_id inválido: {conversation_id!r}")

    base_dir = (presence_dir or DEFAULT_PRESENCE_DIR).expanduser()
    lock_path = base_dir / f"{conversation_id}.lock"
    if not lock_path.exists():
        return

    fd = os.open(lock_path, os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EACCES):
                raise GhosttyLockError(
                    f"La conversación '{conversation_id}' está abierta en Ghostty "
                    f"u otro proceso CLI activo ({lock_path})."
                ) from exc
            raise
        else:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def build_agy_command(
    *,
    prompt: str,
    workspace: Path,
    conversation_id: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    agy_cmd: Sequence[str] = ("agy",),
) -> list[str]:
    """Build the `agy` CLI argv list with validated model/effort flags."""
    norm_model, norm_effort = normalize_model_and_effort(model, effort)

    cmd: list[str] = [
        *agy_cmd,
        "--output-format",
        "stream-json",
        "--dangerously-skip-permissions",
    ]
    if conversation_id:
        cmd.extend(["--conversation", conversation_id])
    if norm_model:
        cmd.extend(["--model", norm_model])
    if norm_effort:
        cmd.extend(["--effort", norm_effort])

    cmd.extend(["--add-dir", str(workspace), "--prompt", prompt])
    return cmd


def parse_stream_json_line(raw_line: str) -> dict[str, Any]:
    """Parse one NDJSON line emitted by `agy --output-format stream-json`."""
    try:
        data = json.loads(raw_line)
    except json.JSONDecodeError:
        return {
            "event": "raw",
            "text_delta": raw_line,
        }

    if not isinstance(data, dict):
        return {
            "event": "raw",
            "raw": {"value": data},
        }

    event_name = str(data.get("event") or "unknown")

    if event_name == "init":
        init_payload = data.get("init") if isinstance(data.get("init"), dict) else None
        return {
            "event": "init",
            "conversation_id": data.get("conversation_id")
            or (init_payload.get("conversation_id") if init_payload else None),
            "raw": data,
        }

    if event_name == "step_update":
        nested = data.get("step_update") if isinstance(data.get("step_update"), dict) else {}
        src = nested if nested else data
        tool_info = src.get("tool_info") if isinstance(src.get("tool_info"), dict) else None
        tool_name = src.get("tool_name")
        if not tool_name and tool_info:
            tool_name = tool_info.get("name")

        return {
            "event": "step_update",
            "conversation_id": data.get("conversation_id") or src.get("conversation_id"),
            "step_type": src.get("step_type"),
            "state": src.get("state"),
            "text_delta": src.get("text_delta"),
            "tool_name": tool_name,
            "tool_info": tool_info,
            "duration_seconds": src.get("duration_seconds"),
            "usage": src.get("usage") if isinstance(src.get("usage"), dict) else None,
        }

    if event_name == "result":
        res = data.get("result") if isinstance(data.get("result"), dict) else data
        return {
            "event": "result",
            "conversation_id": res.get("conversation_id") or data.get("conversation_id"),
            "status": res.get("status"),
            "response": res.get("response"),
            "duration_seconds": res.get("duration_seconds"),
            "num_turns": res.get("num_turns"),
            "usage": res.get("usage") if isinstance(res.get("usage"), dict) else None,
            "error": res.get("error") or data.get("error"),
        }

    return {
        "event": event_name,
        "conversation_id": data.get("conversation_id"),
        "raw": data,
    }


class AgyProcess:
    """Async wrapper around `agy --output-format stream-json` subprocess."""

    def __init__(
        self,
        *,
        prompt: str,
        workspace: Path,
        conversation_id: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        agy_cmd: Sequence[str] = ("agy",),
        presence_dir: Path | None = None,
        stream_limit: int = STREAM_READER_LIMIT,
    ) -> None:
        self.prompt = prompt
        self.workspace = workspace
        self.conversation_id = conversation_id
        self.model = model
        self.effort = effort
        self.agy_cmd = tuple(agy_cmd)
        self.presence_dir = presence_dir
        self.stream_limit = stream_limit

        self.proc: asyncio.subprocess.Process | None = None
        self.stderr_lines: list[str] = []
        self._stderr_task: asyncio.Task[None] | None = None
        self._cancelled = False

    async def start(self) -> None:
        """Validate conversation lock and spawn the `agy` subprocess."""
        if self.conversation_id:
            check_conversation_lock(self.conversation_id, presence_dir=self.presence_dir)

        cmd = build_agy_command(
            prompt=self.prompt,
            workspace=self.workspace,
            conversation_id=self.conversation_id,
            model=self.model,
            effort=self.effort,
            agy_cmd=self.agy_cmd,
        )

        self.proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(self.workspace),
            limit=self.stream_limit,
            start_new_session=True,
        )
        self._stderr_task = asyncio.create_task(self._drain_stderr())

    async def _drain_stderr(self) -> None:
        if self.proc is None or self.proc.stderr is None:
            return
        while True:
            raw = await self.proc.stderr.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if line:
                self.stderr_lines.append(line)

    async def iter_events(self) -> AsyncIterator[dict[str, Any]]:
        """Yield parsed NDJSON event dicts from stdout until EOF."""
        if self.proc is None or self.proc.stdout is None:
            raise RuntimeError("AgyProcess no ha sido iniciado")

        while True:
            raw = await self.proc.stdout.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            yield parse_stream_json_line(line)

        await self.wait()

    async def wait(self) -> int:
        """Wait for subprocess exit and stderr drain to complete."""
        if self.proc is None:
            raise RuntimeError("AgyProcess no ha sido iniciado")
        rc = await self.proc.wait()
        if self._stderr_task is not None:
            await self._stderr_task
        return rc

    async def cancel(self, grace_seconds: float = 3.0) -> None:
        """Terminate the entire process group cleanly (`SIGTERM` -> `SIGKILL`)."""
        self._cancelled = True
        proc = self.proc
        if proc is None:
            return

        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                await proc.wait()
            else:
                try:
                    await asyncio.wait_for(proc.wait(), timeout=grace_seconds)
                except TimeoutError:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    await proc.wait()

        if self._stderr_task is not None:
            await self._stderr_task
