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
