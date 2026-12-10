import asyncio
import os
import sys
import time
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.runner import (
    ConversationBusyError,
    GhosttyLockError,
    JobCreate,
    JobManager,
    normalize_model_and_effort,
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _write_fake_agy(tmp_path: Path) -> Path:
    script = tmp_path / "fake_agy.py"
    script.write_text(
        """\
import json
import os
import signal
import subprocess
import sys
import time

args = sys.argv[1:]
mode = os.environ.get("FAKE_AGY_MODE", "normal")

if mode == "echo_args":
    print(json.dumps({"event": "init", "conversation_id": "conv-args", "init": {"args": args}}), flush=True)
    print(json.dumps({"event": "result", "result": {"conversation_id": "conv-args", "status": "SUCCESS", "response": "ok"}}), flush=True)
    sys.exit(0)

if mode == "large_output":
    big_text = "X" * (300 * 1024)  # 300 KB > 64 KB default StreamReader limit
    print(json.dumps({"event": "init", "conversation_id": "conv-big", "init": {}}), flush=True)
    print(
        json.dumps({
            "event": "step_update",
            "step_type": "tool",
            "state": "completed",
            "tool_name": "read_file",
            "tool_info": {"name": "read_file", "parameters": {"path": "big.txt"}, "output": big_text},
        }),
        flush=True,
    )
    print(
        json.dumps({
            "event": "result",
            "result": {"conversation_id": "conv-big", "status": "SUCCESS", "response": "done", "num_turns": 1},
        }),
        flush=True,
    )
    sys.exit(0)

if mode == "slow_stream":
    print(json.dumps({"event": "init", "conversation_id": "conv-slow", "init": {}}), flush=True)
    time.sleep(0.15)
    print(json.dumps({"event": "step_update", "step_type": "agent_response", "state": "running", "text_delta": "part1"}), flush=True)
    time.sleep(0.25)
    print(json.dumps({"event": "step_update", "step_type": "agent_response", "state": "running", "text_delta": "part2"}), flush=True)
    time.sleep(0.15)
    print(json.dumps({"event": "result", "result": {"conversation_id": "conv-slow", "status": "SUCCESS", "response": "part1part2"}}), flush=True)
    sys.exit(0)

if mode == "spawn_child_and_wait":
    if os.environ.get("FAKE_IGNORE_SIGTERM") == "1":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    pid_file = os.environ["FAKE_CHILD_PID_FILE"]
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    with open(pid_file, "w", encoding="utf-8") as fh:
        fh.write(str(child.pid))
    print(json.dumps({"event": "init", "conversation_id": "conv-cancel", "init": {}}), flush=True)
    while True:
        time.sleep(0.5)

if mode == "fail_nonzero":
    print(json.dumps({"event": "init", "conversation_id": "conv-err", "init": {}}), flush=True)
    print("boom on stderr", file=sys.stderr, flush=True)
    sys.exit(2)

if mode == "interleaved_raw_and_result_error":
    print("WARN: non-json debug line", flush=True)
    print(json.dumps({"event": "init", "conversation_id": "conv-raw", "init": {}}), flush=True)
    print(json.dumps({"event": "result", "result": {"conversation_id": "conv-raw", "status": "ERROR", "error": "quota exceeded"}}), flush=True)
    sys.exit(0)

if mode == "huge_line":
    pid_file = os.environ.get("FAKE_HUGE_PID_FILE")
    if pid_file:
        with open(pid_file, "w", encoding="utf-8") as fh:
            fh.write(str(os.getpid()))
    print(json.dumps({"event": "init", "conversation_id": "conv-huge", "init": {}}), flush=True)
    print("Y" * (17 * 1024 * 1024), flush=True)  # > 16 MB STREAM_READER_LIMIT
    time.sleep(60)
    sys.exit(0)

sys.exit(0)
""",
        encoding="utf-8",
    )
    return script


def _write_fake_notify(tmp_path: Path) -> tuple[Path, Path]:
    marker = tmp_path / "notify_called.txt"
    script = tmp_path / "fake_notify.py"
    script.write_text(
        f"""\
import sys
with open({str(marker)!r}, "a", encoding="utf-8") as fh:
    fh.write((sys.argv[1] if len(sys.argv) > 1 else "") + "\\n")
""",
        encoding="utf-8",
    )
    return script, marker


def _is_pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def test_model_and_effort_normalization_and_validation() -> None:
    assert normalize_model_and_effort("gemini-4-hydrogen", "high") == (
        "gemini-4-hydrogen",
        "high",
    )
    assert normalize_model_and_effort("gemini-4-neon-low", "low") == (
        "gemini-4-neon",
        "low",
    )
    assert normalize_model_and_effort("GEMINI-4-NEON-LOW", "low") == (
        "GEMINI-4-NEON",
        "low",
    )
    assert normalize_model_and_effort("gemini-4-neon-low", None) == (
        "gemini-4-neon-low",
        None,
    )

    with pytest.raises(ValueError, match="conflicto"):
        normalize_model_and_effort("gemini-4-neon-low", "high")

    with pytest.raises(ValueError, match="Effort inválido"):
        normalize_model_and_effort("gemini-4-hydrogen", "ultra")

    job = JobCreate(prompt="Hola", model="claude-opus-5-5-medium", effort="medium")
    assert job.model == "claude-opus-5-5"
    assert job.effort == "medium"

    with pytest.raises(ValidationError):
        JobCreate(prompt="   ")

    with pytest.raises(ValidationError):
        JobCreate(prompt="Hola", model="gemini-4-neon-low", effort="high")


@pytest.mark.anyio
async def test_manager_handles_large_ndjson_lines_over_256kb(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_agy = _write_fake_agy(tmp_path)
    monkeypatch.setenv("FAKE_AGY_MODE", "large_output")

    ws = tmp_path / "workspace"
    ws.mkdir()
    state_dir = tmp_path / "state"
    presence_dir = tmp_path / "presence"
    presence_dir.mkdir()

    manager = JobManager(
        base_dir=tmp_path,
        state_dir=state_dir,
        presence_dir=presence_dir,
        agy_cmd=(sys.executable, str(fake_agy)),
        notify_cmd=(sys.executable, "-c", "pass"),
    )

    info = await manager.start_job(
        JobCreate(prompt="Lee big.txt", workspace="workspace", model="gemini-4-hydrogen", effort="medium")
    )
    _, queue = manager.subscribe(info.job_id, last_seq=0)
    while True:
        ev = await asyncio.wait_for(queue.get(), timeout=5.0)
        if ev is None:
            break

    final_info = manager.get_job(info.job_id)
    assert final_info.status == "completed"
    assert final_info.conversation_id == "conv-big"

    events = manager.get_events_since(info.job_id, last_seq=0)
    seqs = [ev.seq for ev in events]
    assert seqs == list(range(1, len(events) + 1))

    tool_events = [ev for ev in events if ev.step_type == "tool"]
    assert len(tool_events) == 1
    assert tool_events[0].tool_info is not None
    assert len(tool_events[0].tool_info["output"]) == 300 * 1024


@pytest.mark.anyio
async def test_manager_decoupled_execution_and_replay_from_last_seq(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_agy = _write_fake_agy(tmp_path)
    monkeypatch.setenv("FAKE_AGY_MODE", "slow_stream")

    ws = tmp_path / "ws"
    ws.mkdir()
    state_dir = tmp_path / "state"
    presence_dir = tmp_path / "presence"
    presence_dir.mkdir()

    manager = JobManager(
        base_dir=tmp_path,
        state_dir=state_dir,
        presence_dir=presence_dir,
        agy_cmd=(sys.executable, str(fake_agy)),
        notify_cmd=(sys.executable, "-c", "pass"),
    )

    info = await manager.start_job(JobCreate(prompt="Lento", workspace="ws"))
    missed_initial, queue = manager.subscribe(info.job_id, last_seq=0)
    seen = list(missed_initial)

    # Receive init + first step_update, then disconnect (unsubscribe)
    while len(seen) < 3:
        ev = await asyncio.wait_for(queue.get(), timeout=5.0)
        assert ev is not None
        seen.append(ev)

    last_seen_seq = seen[-1].seq
    manager.unsubscribe(info.job_id, queue)
    assert manager.subscriber_count(info.job_id) == 0

    # Wait for decoupled job to finish without any active subscriber
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if manager.get_job(info.job_id).status == "completed":
            break
        await asyncio.sleep(0.05)

    assert manager.get_job(info.job_id).status == "completed"

    # Reconnect and replay from last_seen_seq
    replayed, queue2 = manager.subscribe(info.job_id, last_seq=last_seen_seq)
    sentinel = await asyncio.wait_for(queue2.get(), timeout=1.0)
    assert sentinel is None

    combined = seen + replayed
    assert [ev.seq for ev in combined] == list(range(1, len(combined) + 1))
    assert any(ev.text_delta == "part2" for ev in replayed)
    assert any(ev.event == "result" and ev.response == "part1part2" for ev in replayed)

    # Fresh JobManager instance can also replay from persisted JSONL on disk
    fresh_manager = JobManager(base_dir=tmp_path, state_dir=state_dir, presence_dir=presence_dir)
    disk_replayed = fresh_manager.get_events_since(info.job_id, last_seq=last_seen_seq)
    assert [ev.seq for ev in disk_replayed] == [ev.seq for ev in replayed]


@pytest.mark.anyio
async def test_manager_detects_active_ghostty_lock_and_ignores_stale_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_agy = _write_fake_agy(tmp_path)
    monkeypatch.setenv("FAKE_AGY_MODE", "echo_args")

    ws = tmp_path / "ws"
    ws.mkdir()
    presence_dir = tmp_path / "presence"
    presence_dir.mkdir()

    # 1) Stale 0-byte lock file should NOT block
    stale_conv = "stale-conv-123"
    (presence_dir / f"{stale_conv}.lock").write_text("", encoding="utf-8")

    manager = JobManager(
        base_dir=tmp_path,
        state_dir=tmp_path / "state",
        presence_dir=presence_dir,
        agy_cmd=(sys.executable, str(fake_agy)),
        notify_cmd=(sys.executable, "-c", "pass"),
    )
    info = await manager.start_job(
        JobCreate(prompt="hola", workspace="ws", conversation_id=stale_conv)
    )
    _, q = manager.subscribe(info.job_id, last_seq=0)
    while await asyncio.wait_for(q.get(), timeout=5.0) is not None:
        pass
    assert manager.get_job(info.job_id).status == "completed"

    # 2) Active flock held by another process MUST raise GhosttyLockError
    active_conv = "active-conv-456"
    active_lock = presence_dir / f"{active_conv}.lock"
    locker = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        (
            "import fcntl, sys, time; "
            "f = open(sys.argv[1], 'w'); "
            "fcntl.flock(f, fcntl.LOCK_EX); "
            "print('LOCKED', flush=True); "
            "time.sleep(30)"
        ),
        str(active_lock),
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        assert locker.stdout is not None
        ready = await asyncio.wait_for(locker.stdout.readline(), timeout=3.0)
        assert b"LOCKED" in ready

        with pytest.raises(GhosttyLockError):
            await manager.start_job(
                JobCreate(prompt="hola", workspace="ws", conversation_id=active_conv)
            )
    finally:
        locker.terminate()
        await locker.wait()


@pytest.mark.anyio
async def test_manager_cancel_terminates_process_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_agy = _write_fake_agy(tmp_path)
    pid_file = tmp_path / "child.pid"
    monkeypatch.setenv("FAKE_AGY_MODE", "spawn_child_and_wait")
    monkeypatch.setenv("FAKE_CHILD_PID_FILE", str(pid_file))

    ws = tmp_path / "ws"
    ws.mkdir()
    presence_dir = tmp_path / "presence"
    presence_dir.mkdir()

    manager = JobManager(
        base_dir=tmp_path,
        state_dir=tmp_path / "state",
        presence_dir=presence_dir,
        agy_cmd=(sys.executable, str(fake_agy)),
        notify_cmd=(sys.executable, "-c", "pass"),
    )
    info = await manager.start_job(JobCreate(prompt="wait", workspace="ws"))

    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and not pid_file.exists():
        await asyncio.sleep(0.05)
    assert pid_file.exists()
    child_pid = int(pid_file.read_text(encoding="utf-8").strip())
    assert _is_pid_alive(child_pid)

    cancelled_info = await manager.cancel_job(info.job_id)
    assert cancelled_info.status == "cancelled"

    # Give kernel a moment to reap child
    for _ in range(20):
        if not _is_pid_alive(child_pid):
            break
        await asyncio.sleep(0.05)
    assert not _is_pid_alive(child_pid)

    events = manager.get_events_since(info.job_id, last_seq=0)
    assert events[-1].event == "status"
    assert events[-1].status == "cancelled"


@pytest.mark.anyio
async def test_manager_invokes_notify_telegram_based_on_subscribers_and_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_agy = _write_fake_agy(tmp_path)
    fake_notify, marker = _write_fake_notify(tmp_path)
    monkeypatch.setenv("FAKE_AGY_MODE", "slow_stream")

    ws = tmp_path / "ws"
    ws.mkdir()
    presence_dir = tmp_path / "presence"
    presence_dir.mkdir()

    manager = JobManager(
        base_dir=tmp_path,
        state_dir=tmp_path / "state",
        presence_dir=presence_dir,
        agy_cmd=(sys.executable, str(fake_agy)),
        notify_cmd=(sys.executable, str(fake_notify)),
    )

    # Case 1: Active subscriber + notify_on_finish=False -> NO notification
    job1 = await manager.start_job(
        JobCreate(prompt="with sub", workspace="ws", notify_on_finish=False)
    )
    _, q1 = manager.subscribe(job1.job_id, last_seq=0)
    while await asyncio.wait_for(q1.get(), timeout=5.0) is not None:
        pass
    await asyncio.sleep(0.1)
    assert not marker.exists()

    # Case 2: 0 subscribers -> notification triggered
    job2 = await manager.start_job(
        JobCreate(prompt="no sub", workspace="ws", notify_on_finish=False)
    )
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and not marker.exists():
        await asyncio.sleep(0.05)
    assert marker.exists()
    content = marker.read_text(encoding="utf-8")
    assert job2.job_id[:8] in content

    # Case 3: Active subscriber + notify_on_finish=True -> notification triggered
    marker.unlink()
    job3 = await manager.start_job(
        JobCreate(prompt="force notify", workspace="ws", notify_on_finish=True)
    )
    _, q3 = manager.subscribe(job3.job_id, last_seq=0)
    while await asyncio.wait_for(q3.get(), timeout=5.0) is not None:
        pass
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and not marker.exists():
        await asyncio.sleep(0.05)
    assert marker.exists()
    assert job3.job_id[:8] in marker.read_text(encoding="utf-8")


@pytest.mark.anyio
async def test_manager_rejects_escaped_workspace_and_busy_conversation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_agy = _write_fake_agy(tmp_path)
    monkeypatch.setenv("FAKE_AGY_MODE", "slow_stream")

    ws = tmp_path / "ws"
    ws.mkdir()
    presence_dir = tmp_path / "presence"
    presence_dir.mkdir()

    manager = JobManager(
        base_dir=tmp_path,
        state_dir=tmp_path / "state",
        presence_dir=presence_dir,
        agy_cmd=(sys.executable, str(fake_agy)),
        notify_cmd=(sys.executable, "-c", "pass"),
    )

    with pytest.raises(PermissionError):
        await manager.start_job(JobCreate(prompt="escape", workspace="../../etc"))

    job = await manager.start_job(
        JobCreate(prompt="first", workspace="ws", conversation_id="conv-busy")
    )
    try:
        with pytest.raises(ConversationBusyError):
            await manager.start_job(
                JobCreate(prompt="second", workspace="ws", conversation_id="conv-busy")
            )
    finally:
        await manager.cancel_job(job.job_id)


@pytest.mark.anyio
async def test_manager_handles_nonzero_exit_and_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_agy = _write_fake_agy(tmp_path)
    monkeypatch.setenv("FAKE_AGY_MODE", "fail_nonzero")

    ws = tmp_path / "ws"
    ws.mkdir()
    presence_dir = tmp_path / "presence"
    presence_dir.mkdir()

    manager = JobManager(
        base_dir=tmp_path,
        state_dir=tmp_path / "state",
        presence_dir=presence_dir,
        agy_cmd=(sys.executable, str(fake_agy)),
        notify_cmd=(sys.executable, "-c", "pass"),
    )

    info = await manager.start_job(JobCreate(prompt="fail", workspace="ws"))
    _, q = manager.subscribe(info.job_id, last_seq=0)
    while await asyncio.wait_for(q.get(), timeout=5.0) is not None:
        pass

    final_info = manager.get_job(info.job_id)
    assert final_info.status == "error"
    assert final_info.exit_code == 2
    assert final_info.error is not None
    assert "boom on stderr" in final_info.error


@pytest.mark.anyio
async def test_manager_rejects_job_id_path_traversal(tmp_path: Path) -> None:
    escape_file = tmp_path / "secret.jsonl"
    escape_file.write_text('{"seq":1,"job_id":"x","event":"init","timestamp":1.0}\n', encoding="utf-8")

    state_dir = tmp_path / "state"
    manager = JobManager(base_dir=tmp_path, state_dir=state_dir)

    with pytest.raises(KeyError):
        manager.get_events_since("../secret", last_seq=0)


@pytest.mark.anyio
async def test_manager_handles_interleaved_raw_lines_and_result_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_agy = _write_fake_agy(tmp_path)
    monkeypatch.setenv("FAKE_AGY_MODE", "interleaved_raw_and_result_error")

    ws = tmp_path / "ws"
    ws.mkdir()
    presence_dir = tmp_path / "presence"
    presence_dir.mkdir()

    manager = JobManager(
        base_dir=tmp_path,
        state_dir=tmp_path / "state",
        presence_dir=presence_dir,
        agy_cmd=(sys.executable, str(fake_agy)),
        notify_cmd=(sys.executable, "-c", "pass"),
    )

    info = await manager.start_job(JobCreate(prompt="raw", workspace="ws"))
    _, q = manager.subscribe(info.job_id, last_seq=0)
    while await asyncio.wait_for(q.get(), timeout=5.0) is not None:
        pass

    final_info = manager.get_job(info.job_id)
    assert final_info.status == "error"
    assert final_info.exit_code == 0
    assert final_info.error == "quota exceeded"
    events = manager.get_events_since(info.job_id, last_seq=0)
    assert any(ev.event == "raw" and ev.text_delta == "WARN: non-json debug line" for ev in events)


@pytest.mark.anyio
async def test_manager_handles_limit_overrun_without_getting_stuck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_agy = _write_fake_agy(tmp_path)
    pid_file = tmp_path / "huge.pid"
    monkeypatch.setenv("FAKE_AGY_MODE", "huge_line")
    monkeypatch.setenv("FAKE_HUGE_PID_FILE", str(pid_file))

    ws = tmp_path / "ws"
    ws.mkdir()
    presence_dir = tmp_path / "presence"
    presence_dir.mkdir()

    manager = JobManager(
        base_dir=tmp_path,
        state_dir=tmp_path / "state",
        presence_dir=presence_dir,
        agy_cmd=(sys.executable, str(fake_agy)),
        notify_cmd=(sys.executable, "-c", "pass"),
    )

    info = await manager.start_job(
        JobCreate(prompt="huge", workspace="ws", conversation_id="conv-huge")
    )
    _, q = manager.subscribe(info.job_id, last_seq=0)
    while await asyncio.wait_for(q.get(), timeout=10.0) is not None:
        pass

    final_info = manager.get_job(info.job_id)
    assert final_info.status == "error"
    assert final_info.error is not None

    assert pid_file.exists()
    huge_pid = int(pid_file.read_text(encoding="utf-8").strip())
    assert not _is_pid_alive(huge_pid)

    record = manager._jobs[info.job_id]
    assert record.process.proc is not None
    assert record.process.proc.returncode is not None
    assert record.process._stderr_task is not None
    assert record.process._stderr_task.done()

    # Conversation lock in JobManager must be released once job transitions to error
    monkeypatch.setenv("FAKE_AGY_MODE", "echo_args")
    next_info = await manager.start_job(
        JobCreate(prompt="retry", workspace="ws", conversation_id="conv-huge")
    )
    _, q2 = manager.subscribe(next_info.job_id, last_seq=0)
    while await asyncio.wait_for(q2.get(), timeout=5.0) is not None:
        pass
    assert manager.get_job(next_info.job_id).status == "completed"


@pytest.mark.anyio
async def test_manager_concurrent_start_job_same_conversation_id_raises_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_agy = _write_fake_agy(tmp_path)
    monkeypatch.setenv("FAKE_AGY_MODE", "slow_stream")

    ws = tmp_path / "ws"
    ws.mkdir()
    presence_dir = tmp_path / "presence"
    presence_dir.mkdir()

    manager = JobManager(
        base_dir=tmp_path,
        state_dir=tmp_path / "state",
        presence_dir=presence_dir,
        agy_cmd=(sys.executable, str(fake_agy)),
        notify_cmd=(sys.executable, "-c", "pass"),
    )

    results = await asyncio.gather(
        manager.start_job(
            JobCreate(prompt="first", workspace="ws", conversation_id="conv-race")
        ),
        manager.start_job(
            JobCreate(prompt="second", workspace="ws", conversation_id="conv-race")
        ),
        return_exceptions=True,
    )

    successes = [r for r in results if not isinstance(r, BaseException)]
    errors = [r for r in results if isinstance(r, BaseException)]

    assert len(successes) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], ConversationBusyError)

    await manager.cancel_job(successes[0].job_id)


@pytest.mark.anyio
async def test_agy_process_cancel_reaps_stderr_and_proc_on_edge_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.runner.agy_process import AgyProcess

    fake_agy = _write_fake_agy(tmp_path)
    ws = tmp_path / "ws"
    ws.mkdir()

    # Case 1: proc.returncode is already set before cancel()
    monkeypatch.setenv("FAKE_AGY_MODE", "fail_nonzero")
    proc1 = AgyProcess(prompt="x", workspace=ws, agy_cmd=(sys.executable, str(fake_agy)))
    await proc1.start()
    assert proc1.proc is not None
    await proc1.proc.wait()
    assert proc1.proc.returncode == 2
    await proc1.cancel()
    assert proc1._stderr_task is not None
    assert proc1._stderr_task.done()
    assert "boom on stderr" in proc1.stderr_lines

    # Case 2: os.killpg raises ProcessLookupError before proc.wait() has been called
    proc2 = AgyProcess(prompt="y", workspace=ws, agy_cmd=(sys.executable, str(fake_agy)))
    await proc2.start()
    assert proc2.proc is not None
    # Wait briefly via polling OS-level wait or just let fake_agy exit, then simulate ProcessLookupError
    await asyncio.sleep(0.15)

    def _raise_lookup(pid: int, sig: int) -> None:
        raise ProcessLookupError

    monkeypatch.setattr(os, "killpg", _raise_lookup)
    await proc2.cancel()
    assert proc2.proc.returncode == 2
    assert proc2._stderr_task is not None
    assert proc2._stderr_task.done()


@pytest.mark.anyio
async def test_manager_task_cancellation_kills_subprocess_and_reaps_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_agy = _write_fake_agy(tmp_path)
    pid_file = tmp_path / "child_cancel.pid"
    monkeypatch.setenv("FAKE_AGY_MODE", "spawn_child_and_wait")
    monkeypatch.setenv("FAKE_CHILD_PID_FILE", str(pid_file))

    ws = tmp_path / "ws"
    ws.mkdir()
    presence_dir = tmp_path / "presence"
    presence_dir.mkdir()

    manager = JobManager(
        base_dir=tmp_path,
        state_dir=tmp_path / "state",
        presence_dir=presence_dir,
        agy_cmd=(sys.executable, str(fake_agy)),
        notify_cmd=(sys.executable, "-c", "pass"),
    )

    info = await manager.start_job(
        JobCreate(prompt="wait", workspace="ws", conversation_id="conv-task-cancel")
    )
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and not pid_file.exists():
        await asyncio.sleep(0.05)
    assert pid_file.exists()
    child_pid = int(pid_file.read_text(encoding="utf-8").strip())
    assert _is_pid_alive(child_pid)

    record = manager._jobs[info.job_id]
    assert record.task is not None
    record.task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await record.task

    assert manager.get_job(info.job_id).status == "cancelled"
    assert record.process.proc is not None
    assert record.process.proc.returncode is not None
    assert record.process._stderr_task is not None
    assert record.process._stderr_task.done()

    for _ in range(20):
        if not _is_pid_alive(child_pid):
            break
        await asyncio.sleep(0.05)
    assert not _is_pid_alive(child_pid)


@pytest.mark.anyio
async def test_manager_start_job_rollback_on_startup_failure_leaves_no_stale_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_agy = _write_fake_agy(tmp_path)
    monkeypatch.setenv("FAKE_AGY_MODE", "echo_args")

    ws = tmp_path / "ws"
    ws.mkdir()
    presence_dir = tmp_path / "presence"
    presence_dir.mkdir()

    # Hold an active flock so process.start() raises GhosttyLockError
    conv_id = "conv-rollback"
    lock_path = presence_dir / f"{conv_id}.lock"
    locker = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        (
            "import fcntl, sys, time; "
            "f = open(sys.argv[1], 'w'); "
            "fcntl.flock(f, fcntl.LOCK_EX); "
            "print('LOCKED', flush=True); "
            "time.sleep(30)"
        ),
        str(lock_path),
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        assert locker.stdout is not None
        ready = await asyncio.wait_for(locker.stdout.readline(), timeout=3.0)
        assert b"LOCKED" in ready

        manager = JobManager(
            base_dir=tmp_path,
            state_dir=tmp_path / "state",
            presence_dir=presence_dir,
            agy_cmd=(sys.executable, str(fake_agy)),
            notify_cmd=(sys.executable, "-c", "pass"),
        )

        with pytest.raises(GhosttyLockError):
            await manager.start_job(
                JobCreate(prompt="blocked", workspace="ws", conversation_id=conv_id)
            )
        assert manager.list_jobs() == []
    finally:
        locker.terminate()
        await locker.wait()

    # Once lock is released, starting a job on the same conversation_id must succeed
    info = await manager.start_job(
        JobCreate(prompt="unblocked", workspace="ws", conversation_id=conv_id)
    )
    _, q = manager.subscribe(info.job_id, last_seq=0)
    while await asyncio.wait_for(q.get(), timeout=5.0) is not None:
        pass
    assert manager.get_job(info.job_id).status == "completed"


@pytest.mark.anyio
async def test_manager_reaps_subprocess_on_unexpected_exception_in_run_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_agy = _write_fake_agy(tmp_path)
    pid_file = tmp_path / "unexpected.pid"
    monkeypatch.setenv("FAKE_AGY_MODE", "spawn_child_and_wait")
    monkeypatch.setenv("FAKE_CHILD_PID_FILE", str(pid_file))

    ws = tmp_path / "ws"
    ws.mkdir()
    presence_dir = tmp_path / "presence"
    presence_dir.mkdir()

    manager = JobManager(
        base_dir=tmp_path,
        state_dir=tmp_path / "state",
        presence_dir=presence_dir,
        agy_cmd=(sys.executable, str(fake_agy)),
        notify_cmd=(sys.executable, "-c", "pass"),
    )

    orig_emit = manager._emit_event

    def _boom_on_init(record: object, fields: dict[str, object]) -> object:
        if fields.get("event") == "init":
            raise KeyError("unexpected boom")
        return orig_emit(record, fields)  # type: ignore[arg-type]

    monkeypatch.setattr(manager, "_emit_event", _boom_on_init)

    info = await manager.start_job(
        JobCreate(prompt="wait", workspace="ws", conversation_id="conv-unexpected")
    )
    _, q = manager.subscribe(info.job_id, last_seq=0)
    while await asyncio.wait_for(q.get(), timeout=5.0) is not None:
        pass

    final_info = manager.get_job(info.job_id)
    assert final_info.status == "error"
    assert final_info.error is not None
    assert "unexpected boom" in final_info.error

    assert pid_file.exists()
    child_pid = int(pid_file.read_text(encoding="utf-8").strip())
    for _ in range(20):
        if not _is_pid_alive(child_pid):
            break
        await asyncio.sleep(0.05)
    assert not _is_pid_alive(child_pid)


def _setup_api_manager(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    mode: str = "echo_args",
) -> tuple[JobManager, str]:
    from app.auth import create_session_token, hash_pin
    from app.main import app

    monkeypatch.setenv("MEWTWO_ENV_FILE", str(tmp_path / "nonexistent.env"))
    monkeypatch.setenv("MEWTWO_BASE_DIR", str(tmp_path))
    salt = "testsalt1234"
    secret = "test-session-secret-0123456789abcdef"
    monkeypatch.setenv("MEWTWO_PIN_HASH", hash_pin("123456", salt, iterations=10_000))
    monkeypatch.setenv("MEWTWO_PIN_SALT", salt)
    monkeypatch.setenv("MEWTWO_SESSION_SECRET", secret)
    monkeypatch.setenv("FAKE_AGY_MODE", mode)

    fake_agy = _write_fake_agy(tmp_path)
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    presence_dir = tmp_path / "presence"
    presence_dir.mkdir(exist_ok=True)

    manager = JobManager(
        base_dir=tmp_path,
        state_dir=tmp_path / "state",
        presence_dir=presence_dir,
        agy_cmd=(sys.executable, str(fake_agy)),
        notify_cmd=(sys.executable, "-c", "pass"),
    )
    app.state.job_manager = manager
    token = create_session_token(secret)
    return manager, token


def test_api_jobs_auth_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from app.auth import SESSION_COOKIE_NAME
    from app.main import app

    _setup_api_manager(tmp_path, monkeypatch)
    try:
        with TestClient(app) as client:
            assert client.post("/api/jobs", json={"prompt": "hola", "workspace": "ws"}).status_code == 401
            assert client.get("/api/jobs").status_code == 401
            assert client.get("/api/jobs/nonexistent").status_code == 401
            assert client.post("/api/jobs/nonexistent/cancel").status_code == 401
            assert client.get("/api/projects").status_code == 401

            with pytest.raises(WebSocketDisconnect) as exc_info, client.websocket_connect(
                "/ws/jobs/nonexistent"
            ):
                pass
            assert exc_info.value.code == 1008

            client.cookies.set(SESSION_COOKIE_NAME, "invalid.token")
            assert client.get("/api/jobs").status_code == 401
            with pytest.raises(WebSocketDisconnect) as exc_info_invalid, client.websocket_connect(
                "/ws/jobs/nonexistent"
            ):
                pass
            assert exc_info_invalid.value.code == 1008
    finally:
        app.state.job_manager = None


def test_api_jobs_create_list_get_and_ws_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from app.auth import SESSION_COOKIE_NAME
    from app.main import app

    _, token = _setup_api_manager(tmp_path, monkeypatch, mode="echo_args")
    try:
        with TestClient(app) as client:
            client.cookies.set(SESSION_COOKIE_NAME, token)

            resp = client.post(
                "/api/jobs",
                json={"prompt": "hola mundo", "workspace": "ws", "model": "gemini-4-hydrogen", "effort": "high"},
            )
            assert resp.status_code == 201
            job = resp.json()
            job_id = job["job_id"]
            assert job["status"] in ("running", "completed")

            listed = client.get("/api/jobs")
            assert listed.status_code == 200
            assert any(item["job_id"] == job_id for item in listed.json())

            fetched = client.get(f"/api/jobs/{job_id}")
            assert fetched.status_code == 200
            assert fetched.json()["job_id"] == job_id

            assert client.get("/api/jobs/unknown-job-id").status_code == 404

            events: list[dict[str, object]] = []
            with client.websocket_connect(f"/ws/jobs/{job_id}") as ws:
                ws.send_json({"type": "ping"})
                got_pong = False
                while True:
                    try:
                        raw = ws.receive_text()
                    except WebSocketDisconnect:
                        break
                    msg = json.loads(raw)
                    if msg.get("type") == "pong":
                        got_pong = True
                        continue
                    events.append(msg)
                assert got_pong

            seqs = [ev["seq"] for ev in events]
            assert seqs == list(range(1, len(events) + 1))
            assert any(ev.get("event") == "result" and ev.get("response") == "ok" for ev in events)
            assert events[-1]["event"] == "status"
            assert events[-1]["status"] == "completed"
    finally:
        app.state.job_manager = None


def test_api_ws_disconnect_and_reconnect_with_last_seq_no_duplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from app.auth import SESSION_COOKIE_NAME
    from app.main import app

    _, token = _setup_api_manager(tmp_path, monkeypatch, mode="slow_stream")
    try:
        with TestClient(app) as client:
            client.cookies.set(SESSION_COOKIE_NAME, token)
            resp = client.post("/api/jobs", json={"prompt": "lento", "workspace": "ws"})
            assert resp.status_code == 201
            job_id = resp.json()["job_id"]

            seen: list[dict[str, object]] = []
            with client.websocket_connect(f"/ws/jobs/{job_id}") as ws:
                while len(seen) < 3:
                    seen.append(json.loads(ws.receive_text()))

            last_seen_seq = int(seen[-1]["seq"])  # type: ignore[arg-type]

            # Wait for decoupled job to finish while WebSocket is disconnected
            deadline = time.monotonic() + 5.0
            final_status = None
            while time.monotonic() < deadline:
                status_resp = client.get(f"/api/jobs/{job_id}")
                assert status_resp.status_code == 200
                final_status = status_resp.json()["status"]
                if final_status == "completed":
                    break
                time.sleep(0.05)
            assert final_status == "completed"

            # Reconnect with ?last_seq=N and verify exact remaining events without duplicates
            replayed: list[dict[str, object]] = []
            with client.websocket_connect(f"/ws/jobs/{job_id}?last_seq={last_seen_seq}") as ws2:
                while True:
                    try:
                        replayed.append(json.loads(ws2.receive_text()))
                    except WebSocketDisconnect:
                        break

            combined = seen + replayed
            assert [ev["seq"] for ev in combined] == list(range(1, len(combined) + 1))
            assert all(int(ev["seq"]) > last_seen_seq for ev in replayed)  # type: ignore[arg-type]
            assert any(ev.get("text_delta") == "part2" for ev in replayed)
            assert any(ev.get("event") == "result" and ev.get("response") == "part1part2" for ev in replayed)
            assert replayed[-1]["event"] == "status"
            assert replayed[-1]["status"] == "completed"
    finally:
        app.state.job_manager = None


def test_api_jobs_cancel_via_http_and_ws(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from app.auth import SESSION_COOKIE_NAME
    from app.main import app

    pid_file_http = tmp_path / "http_child.pid"
    _, token = _setup_api_manager(tmp_path, monkeypatch, mode="spawn_child_and_wait")
    monkeypatch.setenv("FAKE_CHILD_PID_FILE", str(pid_file_http))
    try:
        with TestClient(app) as client:
            client.cookies.set(SESSION_COOKIE_NAME, token)

            # 1) HTTP POST /api/jobs/{job_id}/cancel
            resp = client.post("/api/jobs", json={"prompt": "wait http", "workspace": "ws"})
            assert resp.status_code == 201
            job_id_http = resp.json()["job_id"]

            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and not pid_file_http.exists():
                time.sleep(0.05)
            assert pid_file_http.exists()
            child_pid_http = int(pid_file_http.read_text(encoding="utf-8").strip())
            assert _is_pid_alive(child_pid_http)

            cancel_resp = client.post(f"/api/jobs/{job_id_http}/cancel")
            assert cancel_resp.status_code == 200
            assert cancel_resp.json()["status"] == "cancelled"

            for _ in range(20):
                if not _is_pid_alive(child_pid_http):
                    break
                time.sleep(0.05)
            assert not _is_pid_alive(child_pid_http)
            assert client.post("/api/jobs/missing-id/cancel").status_code == 404

            # 2) WS {"action": "cancel"}
            pid_file_ws = tmp_path / "ws_child.pid"
            monkeypatch.setenv("FAKE_CHILD_PID_FILE", str(pid_file_ws))
            resp2 = client.post("/api/jobs", json={"prompt": "wait ws", "workspace": "ws"})
            assert resp2.status_code == 201
            job_id_ws = resp2.json()["job_id"]

            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and not pid_file_ws.exists():
                time.sleep(0.05)
            assert pid_file_ws.exists()
            child_pid_ws = int(pid_file_ws.read_text(encoding="utf-8").strip())
            assert _is_pid_alive(child_pid_ws)

            ws_events: list[dict[str, object]] = []
            with client.websocket_connect(f"/ws/jobs/{job_id_ws}") as ws:
                ws.send_json({"action": "cancel"})
                while True:
                    try:
                        ws_events.append(json.loads(ws.receive_text()))
                    except WebSocketDisconnect:
                        break

            assert any(ev.get("event") == "status" and ev.get("status") == "cancelled" for ev in ws_events)
            assert client.get(f"/api/jobs/{job_id_ws}").json()["status"] == "cancelled"
            for _ in range(20):
                if not _is_pid_alive(child_pid_ws):
                    break
                time.sleep(0.05)
            assert not _is_pid_alive(child_pid_ws)
    finally:
        app.state.job_manager = None


def test_api_jobs_conflict_409_and_workspace_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    from fastapi.testclient import TestClient

    from app.auth import SESSION_COOKIE_NAME
    from app.main import app

    manager, token = _setup_api_manager(tmp_path, monkeypatch, mode="slow_stream")
    lock_path = manager.presence_dir / "conv-locked.lock"
    locker = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import fcntl, sys, time; "
                "f = open(sys.argv[1], 'w'); "
                "fcntl.flock(f, fcntl.LOCK_EX); "
                "print('LOCKED', flush=True); "
                "time.sleep(30)"
            ),
            str(lock_path),
        ],
        stdout=subprocess.PIPE,
    )
    try:
        assert locker.stdout is not None
        ready = locker.stdout.readline()
        assert b"LOCKED" in ready

        with TestClient(app) as client:
            client.cookies.set(SESSION_COOKIE_NAME, token)

            # GhosttyLockError -> 409
            r_lock = client.post(
                "/api/jobs",
                json={"prompt": "locked", "workspace": "ws", "conversation_id": "conv-locked"},
            )
            assert r_lock.status_code == 409

            # ConversationBusyError -> 409
            r1 = client.post(
                "/api/jobs",
                json={"prompt": "first", "workspace": "ws", "conversation_id": "conv-busy-api"},
            )
            assert r1.status_code == 201
            r2 = client.post(
                "/api/jobs",
                json={"prompt": "second", "workspace": "ws", "conversation_id": "conv-busy-api"},
            )
            assert r2.status_code == 409
            client.post(f"/api/jobs/{r1.json()['job_id']}/cancel")

            # Workspace escape -> 403
            r_escape = client.post(
                "/api/jobs",
                json={"prompt": "escape", "workspace": "../../etc"},
            )
            assert r_escape.status_code == 403

            # Missing workspace directory -> 400
            r_missing = client.post(
                "/api/jobs",
                json={"prompt": "missing", "workspace": "no-such-dir"},
            )
            assert r_missing.status_code == 400

            # Invalid model/effort combination -> 422
            r_bad_model = client.post(
                "/api/jobs",
                json={
                    "prompt": "bad model",
                    "workspace": "ws",
                    "model": "gemini-4-neon-low",
                    "effort": "high",
                },
            )
            assert r_bad_model.status_code == 422
    finally:
        locker.terminate()
        locker.wait(timeout=5)
        app.state.job_manager = None


def test_api_projects_lists_non_hidden_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from app.auth import SESSION_COOKIE_NAME
    from app.main import app

    _, token = _setup_api_manager(tmp_path, monkeypatch)
    (tmp_path / "proj-alpha").mkdir()
    (tmp_path / "proj-beta").mkdir()
    (tmp_path / ".hidden-secret").mkdir()
    (tmp_path / ".hidden-target").mkdir()
    (tmp_path / "alias-to-hidden").symlink_to(tmp_path / ".hidden-target")
    (tmp_path / "plain-file.txt").write_text("x", encoding="utf-8")

    try:
        with TestClient(app) as client:
            client.cookies.set(SESSION_COOKIE_NAME, token)
            resp = client.get("/api/projects")
            assert resp.status_code == 200
            data = resp.json()
            names = [item["name"] for item in data["projects"]]
            paths = [item["path"] for item in data["projects"]]

            assert "proj-alpha" in names
            assert "proj-beta" in names
            assert ".hidden-secret" not in names
            assert "alias-to-hidden" not in names
            assert "plain-file.txt" not in names
            assert all(not name.startswith(".") for name in names)
            assert str((tmp_path / "proj-alpha").resolve()) in paths
            assert str((tmp_path / "proj-beta").resolve()) in paths
    finally:
        app.state.job_manager = None


def test_api_ws_disk_only_replay_and_unknown_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from app.auth import SESSION_COOKIE_NAME
    from app.main import app

    manager, token = _setup_api_manager(tmp_path, monkeypatch, mode="echo_args")
    persisted_id = "diskjob123"
    jsonl_path = manager.state_dir / f"{persisted_id}.jsonl"
    jsonl_path.write_text(
        "\n".join(
            [
                json.dumps({"seq": 1, "job_id": persisted_id, "event": "status", "status": "running", "timestamp": 1.0}),
                json.dumps({"seq": 2, "job_id": persisted_id, "event": "init", "conversation_id": "c1", "timestamp": 2.0}),
                json.dumps({"seq": 3, "job_id": persisted_id, "event": "status", "status": "completed", "timestamp": 3.0}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    try:
        with TestClient(app) as client:
            client.cookies.set(SESSION_COOKIE_NAME, token)

            # Unknown job_id rejects with 1008
            with pytest.raises(WebSocketDisconnect) as exc_info, client.websocket_connect(
                "/ws/jobs/does-not-exist"
            ):
                pass
            assert exc_info.value.code == 1008

            # Disk-only job replays seq > last_seq and closes cleanly
            replayed: list[dict[str, object]] = []
            with client.websocket_connect(f"/ws/jobs/{persisted_id}?last_seq=1") as ws:
                while True:
                    try:
                        replayed.append(json.loads(ws.receive_text()))
                    except WebSocketDisconnect:
                        break

            assert [ev["seq"] for ev in replayed] == [2, 3]
            assert replayed[-1]["status"] == "completed"
    finally:
        app.state.job_manager = None


@pytest.mark.anyio
async def test_manager_allowed_exact_dirs_permits_exact_root_but_rejects_children(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_agy = _write_fake_agy(tmp_path)
    monkeypatch.setenv("FAKE_AGY_MODE", "echo_args")

    base_dir = tmp_path / "Desarrollo"
    base_dir.mkdir()
    extra_root = tmp_path / "home_root"
    extra_root.mkdir()
    extra_child = extra_root / ".ssh"
    extra_child.mkdir()
    vault_dir = tmp_path / "ObsidianVault"
    vault_dir.mkdir()

    manager = JobManager(
        base_dir=base_dir,
        allowed_exact_dirs=(extra_root, vault_dir),
        state_dir=tmp_path / "state",
        presence_dir=tmp_path / "presence",
        agy_cmd=(sys.executable, str(fake_agy)),
        notify_cmd=(sys.executable, "-c", "pass"),
    )

    # Exact allowed roots succeed even though they are outside base_dir
    for target in (str(extra_root), str(vault_dir)):
        info = await manager.start_job(JobCreate(prompt="ok", workspace=target))
        _, q = manager.subscribe(info.job_id, last_seq=0)
        while await asyncio.wait_for(q.get(), timeout=5.0) is not None:
            pass
        assert manager.get_job(info.job_id).status == "completed"

    # Arbitrary child or sibling outside base_dir is still rejected
    with pytest.raises(PermissionError):
        await manager.start_job(JobCreate(prompt="nope", workspace=str(extra_child)))
    with pytest.raises(PermissionError):
        await manager.start_job(JobCreate(prompt="nope", workspace="file\x00.txt"))


def test_api_ws_aborted_handshake_leaves_zero_subscribers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import WebSocket
    from fastapi.testclient import TestClient

    from app.auth import SESSION_COOKIE_NAME
    from app.main import app

    manager, token = _setup_api_manager(tmp_path, monkeypatch, mode="slow_stream")

    async def _abort_accept(self: WebSocket) -> None:
        raise RuntimeError("aborted handshake")

    monkeypatch.setattr(WebSocket, "accept", _abort_accept)

    try:
        with TestClient(app) as client:
            client.cookies.set(SESSION_COOKIE_NAME, token)
            resp = client.post("/api/jobs", json={"prompt": "handshake", "workspace": "ws"})
            assert resp.status_code == 201
            job_id = resp.json()["job_id"]

            with pytest.raises(RuntimeError, match="aborted handshake"), client.websocket_connect(
                f"/ws/jobs/{job_id}"
            ):
                pass

            assert manager.subscriber_count(job_id) == 0
            client.post(f"/api/jobs/{job_id}/cancel")
    finally:
        app.state.job_manager = None


def test_api_ws_cancel_followed_by_immediate_disconnect_completes_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from app.auth import SESSION_COOKIE_NAME
    from app.main import app

    pid_file = tmp_path / "ws_disconnect_child.pid"
    _, token = _setup_api_manager(tmp_path, monkeypatch, mode="spawn_child_and_wait")
    monkeypatch.setenv("FAKE_CHILD_PID_FILE", str(pid_file))
    monkeypatch.setenv("FAKE_IGNORE_SIGTERM", "1")

    try:
        with TestClient(app) as client:
            client.cookies.set(SESSION_COOKIE_NAME, token)
            resp = client.post("/api/jobs", json={"prompt": "wait", "workspace": "ws"})
            assert resp.status_code == 201
            job_id = resp.json()["job_id"]

            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and not pid_file.exists():
                time.sleep(0.05)
            assert pid_file.exists()
            child_pid = int(pid_file.read_text(encoding="utf-8").strip())
            assert _is_pid_alive(child_pid)

            with client.websocket_connect(f"/ws/jobs/{job_id}") as ws:
                ws.send_json({"action": "cancel"})
                # Immediately disconnect during the 3s SIGTERM -> SIGKILL grace window

            deadline = time.monotonic() + 6.0
            final_status = None
            while time.monotonic() < deadline:
                status_resp = client.get(f"/api/jobs/{job_id}")
                assert status_resp.status_code == 200
                final_status = status_resp.json()["status"]
                if final_status == "cancelled":
                    break
                time.sleep(0.1)

            assert final_status == "cancelled"
            for _ in range(20):
                if not _is_pid_alive(child_pid):
                    break
                time.sleep(0.05)
            assert not _is_pid_alive(child_pid)
    finally:
        app.state.job_manager = None
