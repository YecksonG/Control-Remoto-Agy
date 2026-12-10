from __future__ import annotations

import asyncio
import codecs
import contextlib
import fcntl
import json
import os
import pty
import signal
import struct
import termios
from pathlib import Path

import anyio
from fastapi import WebSocket, WebSocketDisconnect

DEFAULT_COLS = 80
DEFAULT_ROWS = 24
MIN_DIM = 1
MAX_DIM = 500
READ_CHUNK_SIZE = 65536
TERMINATE_TIMEOUT = 1.0


def clamp_dimension(value: int) -> int:
    """Clamp terminal column/row dimension to `[1, 500]`."""
    return max(MIN_DIM, min(MAX_DIM, value))


def set_pty_winsize(fd: int, rows: int, cols: int) -> None:
    """Apply `TIOCSWINSZ` window dimensions to a PTY file descriptor."""
    winsize = struct.pack(
        "HHHH",
        clamp_dimension(rows),
        clamp_dimension(cols),
        0,
        0,
    )
    fcntl.ioctl(fd, termios.TIOCSWINSZ, winsize)


def resolve_shell(preferred: str | None = None) -> str:
    """Resolve an interactive shell binary path."""
    candidates = [
        preferred,
        os.environ.get("SHELL"),
        "/bin/bash",
        "/bin/sh",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate
    return "/bin/sh"


def _setup_child_tty() -> None:
    """Acquire the slave PTY (already duped to fd 0) as controlling terminal."""
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


async def _write_pty(master_fd: int, data: bytes) -> None:
    """Write all bytes to non-blocking `master_fd`."""
    view = memoryview(data)
    offset = 0
    while offset < len(view):
        try:
            written = os.write(master_fd, view[offset:])
        except BlockingIOError:
            await asyncio.sleep(0.005)
            continue
        except OSError:
            return
        if written <= 0:
            return
        offset += written


def _pgid_exists(pgid: int) -> bool:
    """Return True if at least one process still exists in process group `pgid`."""
    if pgid <= 0:
        return False
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


async def _terminate_process_group(proc: asyncio.subprocess.Process) -> None:
    """Terminate the PTY child process group (`SIGTERM` -> `SIGKILL`) and reap."""
    pgid = proc.pid
    if pgid <= 0:
        return

    loop = asyncio.get_running_loop()
    sigkill_sent = False
    grace_deadline: float | None = None
    try:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError, OSError):
                os.killpg(pgid, signal.SIGTERM)
            grace_deadline = loop.time() + TERMINATE_TIMEOUT
            try:
                await asyncio.wait_for(proc.wait(), timeout=TERMINATE_TIMEOUT)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError, OSError):
                    os.killpg(pgid, signal.SIGKILL)
                sigkill_sent = True
                with contextlib.suppress(TimeoutError, ProcessLookupError, OSError):
                    await asyncio.wait_for(proc.wait(), timeout=TERMINATE_TIMEOUT)

        if _pgid_exists(pgid):
            if not sigkill_sent:
                deadline = (
                    grace_deadline
                    if grace_deadline is not None
                    else loop.time() + TERMINATE_TIMEOUT
                )
                while _pgid_exists(pgid) and loop.time() < deadline:
                    await asyncio.sleep(0.02)
            if _pgid_exists(pgid):
                with contextlib.suppress(ProcessLookupError, OSError):
                    os.killpg(pgid, signal.SIGKILL)
                sigkill_sent = True
    except BaseException:
        if not sigkill_sent and (proc.returncode is None or _pgid_exists(pgid)):
            with contextlib.suppress(ProcessLookupError, OSError):
                os.killpg(pgid, signal.SIGKILL)
        raise


async def run_pty_websocket(
    websocket: WebSocket,
    *,
    shell: str | None = None,
    cwd: Path | None = None,
    cols: int = DEFAULT_COLS,
    rows: int = DEFAULT_ROWS,
) -> None:
    """Bridge an authenticated WebSocket connection to an interactive PTY shell."""
    await websocket.accept()

    master_fd, slave_fd = pty.openpty()
    slave_fd_open = True
    proc: asyncio.subprocess.Process | None = None
    loop = asyncio.get_running_loop()
    reader_registered = False
    reader_task: asyncio.Task[None] | None = None
    writer_task: asyncio.Task[None] | None = None

    try:
        set_pty_winsize(master_fd, rows, cols)

        env = os.environ.copy()
        env["TERM"] = "xterm-256color"
        env["COLORTERM"] = "truecolor"

        if cwd is not None and cwd.is_dir():
            work_dir: str | None = str(cwd)
        elif Path.home().is_dir():
            work_dir = str(Path.home())
        else:
            work_dir = None

        try:
            proc = await asyncio.create_subprocess_exec(
                resolve_shell(shell),
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                cwd=work_dir,
                env=env,
                start_new_session=True,
                preexec_fn=_setup_child_tty,
            )
        finally:
            if slave_fd_open:
                with contextlib.suppress(OSError):
                    os.close(slave_fd)
                slave_fd_open = False

        os.set_blocking(master_fd, False)
        output_queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        send_lock = asyncio.Lock()

        def _on_pty_readable() -> None:
            nonlocal reader_registered
            while True:
                try:
                    chunk = os.read(master_fd, READ_CHUNK_SIZE)
                except BlockingIOError:
                    break
                except OSError:
                    if reader_registered:
                        with contextlib.suppress(Exception):
                            loop.remove_reader(master_fd)
                        reader_registered = False
                    output_queue.put_nowait(None)
                    break

                if not chunk:
                    if reader_registered:
                        with contextlib.suppress(Exception):
                            loop.remove_reader(master_fd)
                        reader_registered = False
                    output_queue.put_nowait(None)
                    break

                output_queue.put_nowait(chunk)

        loop.add_reader(master_fd, _on_pty_readable)
        reader_registered = True

        async def _pty_to_ws() -> None:
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            while True:
                chunk = await output_queue.get()
                if chunk is None:
                    tail = decoder.decode(b"", final=True)
                    if tail:
                        async with send_lock:
                            await websocket.send_text(tail)
                    break
                text = decoder.decode(chunk, final=False)
                if text:
                    async with send_lock:
                        await websocket.send_text(text)

        async def _ws_to_pty() -> None:
            while True:
                try:
                    message = await websocket.receive()
                except WebSocketDisconnect:
                    break

                if message.get("type") == "websocket.disconnect":
                    break

                raw_text = message.get("text")
                if raw_text is not None:
                    if raw_text.startswith("{"):
                        try:
                            payload = json.loads(raw_text)
                        except json.JSONDecodeError:
                            payload = None
                        if isinstance(payload, dict):
                            msg_type = payload.get("type")
                            if msg_type == "resize":
                                raw_cols = payload.get("cols")
                                raw_rows = payload.get("rows")
                                if (
                                    isinstance(raw_cols, int)
                                    and not isinstance(raw_cols, bool)
                                    and isinstance(raw_rows, int)
                                    and not isinstance(raw_rows, bool)
                                ):
                                    with contextlib.suppress(OSError):
                                        set_pty_winsize(master_fd, raw_rows, raw_cols)
                                continue
                            if msg_type == "input":
                                data = payload.get("data")
                                if isinstance(data, str) and data:
                                    await _write_pty(master_fd, data.encode("utf-8"))
                                continue
                            if msg_type == "ping":
                                async with send_lock:
                                    await websocket.send_json({"type": "pong"})
                                continue

                    if raw_text:
                        await _write_pty(master_fd, raw_text.encode("utf-8"))
                    continue

                raw_bytes = message.get("bytes")
                if raw_bytes:
                    await _write_pty(master_fd, raw_bytes)

        reader_task = asyncio.create_task(_pty_to_ws())
        writer_task = asyncio.create_task(_ws_to_pty())

        done, pending = await asyncio.wait(
            {reader_task, writer_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.wait(pending)
            for task in pending:
                if not task.cancelled():
                    with contextlib.suppress(BaseException):
                        task.exception()

        # Propagate unexpected exceptions only if needed; swallow normal disconnects
        for task in done:
            with contextlib.suppress(asyncio.CancelledError, WebSocketDisconnect):
                exc = task.exception()
                if exc is not None:
                    raise exc

        if reader_task in done and writer_task not in done:
            with contextlib.suppress(Exception):
                await websocket.close()
    finally:
        if slave_fd_open:
            with contextlib.suppress(OSError):
                os.close(slave_fd)
        if reader_registered:
            with contextlib.suppress(Exception):
                loop.remove_reader(master_fd)
        with contextlib.suppress(OSError):
            os.close(master_fd)
        with anyio.CancelScope(shield=True):
            try:
                remaining = [
                    t
                    for t in (reader_task, writer_task)
                    if t is not None and not t.done()
                ]
                for task in remaining:
                    task.cancel()
                if remaining:
                    await asyncio.wait(remaining)
                for task in (reader_task, writer_task):
                    if task is not None and task.done() and not task.cancelled():
                        with contextlib.suppress(BaseException):
                            task.exception()
            finally:
                if proc is not None:
                    await _terminate_process_group(proc)
