from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
    WebSocketException,
    status,
)
from pydantic import BaseModel

from app.auth import require_auth, require_ws_auth
from app.config import get_settings
from app.runner.agy_process import GhosttyLockError
from app.runner.conversations import ConversationEntry, ConversationStore
from app.runner.job_manager import ConversationBusyError, JobManager
from app.runner.models import JobCreate, JobInfo, StreamEvent

router = APIRouter()


class ProjectItem(BaseModel):
    """Directory entry exposed by `GET /api/projects`."""

    name: str
    path: str


class ProjectsResponse(BaseModel):
    """Response payload for `GET /api/projects`."""

    projects: list[ProjectItem]


class ConversationsResponse(BaseModel):
    """Response payload for `GET /api/conversations`."""

    conversations: list[ConversationEntry]


class ConversationUpsertRequest(BaseModel):
    """Request payload for `PUT /api/conversations/{conversation_id}`."""

    name: str
    workspace: str | None = None


def get_conversation_store(request: Request) -> ConversationStore:
    state = getattr(request.app, "state", None)
    store = getattr(state, "conversation_store", None) if state is not None else None
    if isinstance(store, ConversationStore):
        return store
    store = ConversationStore()
    if state is not None:
        state.conversation_store = store
    return store


def create_default_job_manager() -> JobManager:
    """Create the default `JobManager` configured from runtime settings."""
    settings = get_settings()
    return JobManager(
        base_dir=settings.base_dir,
        allowed_exact_dirs=(Path("/home/yg"), Path("~/ObsidianVault").expanduser()),
    )


def _ensure_job_manager(app: object) -> JobManager:
    state = getattr(app, "state", None)
    manager = getattr(state, "job_manager", None) if state is not None else None
    if isinstance(manager, JobManager):
        return manager

    manager = create_default_job_manager()
    if state is not None:
        state.job_manager = manager
    return manager


def get_job_manager(request: Request) -> JobManager:
    """Resolve the shared `JobManager` from `app.state`."""
    return _ensure_job_manager(request.app)


def get_ws_job_manager(websocket: WebSocket) -> JobManager:
    """Resolve the shared `JobManager` for WebSocket connections."""
    return _ensure_job_manager(websocket.app)


@router.post(
    "/api/jobs",
    response_model=JobInfo,
    status_code=status.HTTP_201_CREATED,
)
async def create_job(
    payload: JobCreate,
    _user: Annotated[str, Depends(require_auth)],
    job_manager: Annotated[JobManager, Depends(get_job_manager)],
) -> JobInfo:
    """Launch a decoupled `agy` stream-json job."""
    try:
        return await job_manager.start_job(payload)
    except (GhosttyLockError, ConversationBusyError) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except (NotADirectoryError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.get("/api/jobs", response_model=list[JobInfo])
async def list_jobs(
    _user: Annotated[str, Depends(require_auth)],
    job_manager: Annotated[JobManager, Depends(get_job_manager)],
) -> list[JobInfo]:
    """List all known jobs."""
    return job_manager.list_jobs()


@router.get("/api/jobs/{job_id}", response_model=JobInfo)
async def get_job(
    job_id: str,
    _user: Annotated[str, Depends(require_auth)],
    job_manager: Annotated[JobManager, Depends(get_job_manager)],
) -> JobInfo:
    """Return status snapshot for `job_id`."""
    try:
        return job_manager.get_job(job_id)
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc


@router.post("/api/jobs/{job_id}/cancel", response_model=JobInfo)
async def cancel_job(
    job_id: str,
    _user: Annotated[str, Depends(require_auth)],
    job_manager: Annotated[JobManager, Depends(get_job_manager)],
) -> JobInfo:
    """Explicitly cancel a running job and terminate its process group."""
    try:
        return await job_manager.cancel_job(job_id)
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc


@router.get("/api/projects", response_model=ProjectsResponse)
async def list_projects(
    _user: Annotated[str, Depends(require_auth)],
) -> ProjectsResponse:
    """List non-hidden project directories under `base_dir`, plus `/home/yg` and `~/ObsidianVault`."""
    settings = get_settings()
    base_dir = settings.base_dir

    projects: list[ProjectItem] = []
    seen_paths: set[str] = set()

    def _add_dir(path: Path, name: str | None = None) -> None:
        try:
            if not path.is_dir():
                return
            resolved = path.resolve()
        except OSError:
            return

        if name is None and resolved.name.startswith("."):
            return

        resolved_str = str(resolved)
        if resolved_str in seen_paths:
            return
        seen_paths.add(resolved_str)
        projects.append(ProjectItem(name=name or path.name, path=resolved_str))

    if base_dir.is_dir():
        try:
            entries = sorted(base_dir.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            entries = []

        for entry in entries:
            if entry.name.startswith("."):
                continue
            _add_dir(entry)

    _add_dir(Path("/home/yg"), name="yg")
    _add_dir(Path("~/ObsidianVault").expanduser(), name="ObsidianVault")

    return ProjectsResponse(projects=projects)


@router.websocket("/ws/jobs/{job_id}")
async def ws_job_stream(
    websocket: WebSocket,
    job_id: str,
    _user: Annotated[str, Depends(require_ws_auth)],
    job_manager: Annotated[JobManager, Depends(get_ws_job_manager)],
    last_seq: int = 0,
) -> None:
    """Stream job events with `last_seq` replay; disconnecting never kills the job."""
    replay_from = max(0, last_seq)
    disk_only_events: list[StreamEvent] | None = None

    try:
        job_manager.get_job(job_id)
    except KeyError:
        try:
            disk_only_events = job_manager.get_events_since(job_id, last_seq=replay_from)
        except KeyError as exc:
            raise WebSocketException(
                code=status.WS_1008_POLICY_VIOLATION,
                reason="Job no encontrado",
            ) from exc

    await websocket.accept()
    send_lock = asyncio.Lock()

    if disk_only_events is not None:
        try:
            for ev in disk_only_events:
                async with send_lock:
                    await websocket.send_text(ev.model_dump_json(exclude_none=True))
            with contextlib.suppress(Exception):
                await websocket.close(code=status.WS_1000_NORMAL_CLOSURE)
        except (WebSocketDisconnect, RuntimeError):
            pass
        return

    queue: asyncio.Queue[StreamEvent | None] | None = None
    sender_task: asyncio.Task[None] | None = None
    receiver_task: asyncio.Task[None] | None = None

    try:
        missed, queue = job_manager.subscribe(job_id, last_seq=replay_from)

        async def _sender() -> None:
            try:
                for ev in missed:
                    async with send_lock:
                        await websocket.send_text(ev.model_dump_json(exclude_none=True))

                while True:
                    ev = await queue.get()
                    if ev is None:
                        with contextlib.suppress(Exception):
                            async with send_lock:
                                await websocket.close(code=status.WS_1000_NORMAL_CLOSURE)
                        break
                    async with send_lock:
                        await websocket.send_text(ev.model_dump_json(exclude_none=True))
            except (WebSocketDisconnect, RuntimeError):
                return

        async def _receiver() -> None:
            try:
                while True:
                    raw_msg = await websocket.receive_text()
                    try:
                        data = json.loads(raw_msg)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(data, dict):
                        continue

                    if data.get("type") == "ping":
                        async with send_lock:
                            await websocket.send_json({"type": "pong"})
                    elif data.get("action") == "cancel":
                        with contextlib.suppress(KeyError):
                            job_manager.request_cancel(job_id)
            except (WebSocketDisconnect, RuntimeError):
                return

        sender_task = asyncio.create_task(_sender())
        receiver_task = asyncio.create_task(_receiver())

        done, pending = await asyncio.wait(
            {sender_task, receiver_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        for task in done:
            with contextlib.suppress(asyncio.CancelledError):
                task.result()
    finally:
        for task in (sender_task, receiver_task):
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        if queue is not None:
            job_manager.unsubscribe(job_id, queue)


@router.get("/api/conversations", response_model=ConversationsResponse)
async def list_conversations(
    _user: Annotated[str, Depends(require_auth)],
    store: Annotated[ConversationStore, Depends(get_conversation_store)],
) -> ConversationsResponse:
    """List persisted mobile conversations ordered by most recently updated."""
    return ConversationsResponse(conversations=store.list_conversations())


@router.put("/api/conversations/{conversation_id}", response_model=ConversationEntry)
async def upsert_conversation(
    conversation_id: str,
    payload: ConversationUpsertRequest,
    _user: Annotated[str, Depends(require_auth)],
    store: Annotated[ConversationStore, Depends(get_conversation_store)],
) -> ConversationEntry:
    """Create or rename a persisted mobile conversation."""
    try:
        return store.upsert(
            conversation_id,
            name=payload.name,
            workspace=payload.workspace,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
