import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.auth import hash_pin, rate_limiter
from app.main import app
from app.runner import JobManager


@pytest.fixture(autouse=True)
def _reset_rate_limiter() -> None:
    rate_limiter.reset()


def _configure_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    base_dir = tmp_path / "projects"
    proj_dir = base_dir / "demo-app"
    proj_dir.mkdir(parents=True)

    monkeypatch.setattr(os, "environ", os.environ.copy())
    monkeypatch.setenv("MEWTWO_ENV_FILE", str(tmp_path / "nonexistent.env"))
    monkeypatch.setenv("MEWTWO_BASE_DIR", str(base_dir))
    salt = "uisalt1234"
    monkeypatch.setenv("MEWTWO_PIN_HASH", hash_pin("123456", salt, iterations=10_000))
    monkeypatch.setenv("MEWTWO_PIN_SALT", salt)
    monkeypatch.setenv("MEWTWO_SESSION_SECRET", "ui-smoke-secret-0123456789abcdef")
    return base_dir


def test_pwa_and_static_assets_return_200() -> None:
    client = TestClient(app)

    expected_routes = [
        ("/", "text/html"),
        ("/manifest.json", "application/manifest+json"),
        ("/service-worker.js", "javascript"),
        ("/static/icon.svg", "image/svg+xml"),
        ("/static/css/app.css", "text/css"),
        ("/static/js/api.js", "javascript"),
        ("/static/js/chat.js", "javascript"),
        ("/static/js/system-panel.js", "javascript"),
        ("/static/js/vault-files.js", "javascript"),
        ("/static/js/ocr-modal.js", "javascript"),
        ("/static/js/terminal.js", "javascript"),
    ]
    for path, expected_ct in expected_routes:
        res = client.get(path)
        assert res.status_code == 200, f"Expected 200 for {path}, got {res.status_code}"
        assert expected_ct in res.headers.get("content-type", "")

    html = client.get("/").text
    for required_id in (
        'id="login-overlay"',
        'id="select-project"',
        'id="select-model"',
        'id="select-effort"',
        'id="toggle-notify"',
        'id="btn-new-chat"',
        'id="btn-attach-invoice"',
        'id="ocr-modal-root"',
        'id="view-vault"',
        'id="view-system"',
        'id="view-terminal"',
        "/static/js/system-panel.js",
        "/static/js/vault-files.js",
        "/static/js/ocr-modal.js",
        "/static/js/terminal.js",
        "viewport-fit=cover",
    ):
        assert required_id in html

    sw_text = client.get("/service-worker.js").text
    for asset in (
        "/static/js/system-panel.js",
        "/static/js/vault-files.js",
        "/static/js/ocr-modal.js",
        "/static/js/terminal.js",
    ):
        assert asset in sw_text

    manifest = client.get("/manifest.json").json()
    assert manifest["background_color"] == "#08090a"
    assert manifest["theme_color"] == "#08090a"
    assert manifest["display"] == "standalone"


def test_app_css_contains_portfolio_yeckson_palette_and_mobile_rules() -> None:
    css_path = Path(__file__).resolve().parent.parent / "static" / "css" / "app.css"
    css = css_path.read_text(encoding="utf-8")

    for token in (
        "--background: #08090a",
        "--foreground: #f7f8f8",
        "--card: #0c0d12",
        "--accent: #06b6d4",
        "--accent-glow: #22d3ee",
        "--success: #10b981",
        "safe-area-inset-bottom",
        "min-height: 44px",
        "min-width: 0",
    ):
        assert token in css


def test_static_js_has_no_unsafe_innerhtml_or_localstorage_tokens() -> None:
    js_dir = Path(__file__).resolve().parent.parent / "static" / "js"
    js_files = sorted(js_dir.glob("*.js"))
    assert js_files, "Expected JS files in static/js/"

    for js_file in js_files:
        content = js_file.read_text(encoding="utf-8")
        assert "localStorage" not in content, f"Unexpected localStorage usage in {js_file.name}"
        assert "?token=" not in content, f"Unexpected WS query token in {js_file.name}"

        for line_no, line in enumerate(content.splitlines(), start=1):
            if ".innerHTML" in line:
                assert "DOMPurify.sanitize(" in line, (
                    f"Unsafe innerHTML without DOMPurify.sanitize in {js_file.name}:{line_no}: {line}"
                )


def test_all_js_files_pass_node_syntax_check() -> None:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available")

    repo_root = Path(__file__).resolve().parent.parent
    js_files = sorted((repo_root / "static" / "js").glob("*.js"))
    js_files.append(repo_root / "static" / "service-worker.js")

    for js_file in js_files:
        proc = subprocess.run(
            [node_bin, "--check", str(js_file)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"node --check failed for {js_file}: {proc.stderr}"


def test_ui_login_projects_job_and_ws_flow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_dir = _configure_env(tmp_path, monkeypatch)

    fake_agy = tmp_path / "fake_agy.py"
    fake_agy.write_text(
        """\
import json
import sys

print(json.dumps({"event": "init", "conversation_id": "conv-ui-1", "init": {}}), flush=True)
print(json.dumps({
    "event": "step_update",
    "step_type": "agent_response",
    "state": "running",
    "text_delta": "Hola <img src=x onerror=alert(1)>"
}), flush=True)
print(json.dumps({
    "event": "result",
    "result": {"conversation_id": "conv-ui-1", "status": "SUCCESS", "response": "Listo", "num_turns": 1}
}), flush=True)
sys.exit(0)
""",
        encoding="utf-8",
    )

    state_dir = tmp_path / "state"
    presence_dir = tmp_path / "presence"
    presence_dir.mkdir()
    manager = JobManager(
        base_dir=base_dir,
        state_dir=state_dir,
        presence_dir=presence_dir,
        agy_cmd=(sys.executable, str(fake_agy)),
    )
    app.state.job_manager = manager

    try:
        with TestClient(app, base_url="https://testserver") as client:
            # Unauthenticated check returns 401
            assert client.get("/api/auth/me").status_code == 401

            # Login with PIN sets HttpOnly cookie
            login_res = client.post("/api/auth/login", json={"pin": "123456"})
            assert login_res.status_code == 200
            assert client.get("/api/auth/me").status_code == 200

            # Projects list
            proj_res = client.get("/api/projects")
            assert proj_res.status_code == 200
            projects = proj_res.json()["projects"]
            assert any(p["name"] == "demo-app" for p in projects)

            # Create job
            job_res = client.post(
                "/api/jobs",
                json={
                    "prompt": "Prueba UI",
                    "workspace": "demo-app",
                    "model": "gemini-4-hydrogen",
                    "effort": "medium",
                    "notify_on_finish": False,
                },
            )
            assert job_res.status_code == 201
            job_id = job_res.json()["job_id"]
            assert re.fullmatch(r"[A-Za-z0-9_-]+", job_id)

            # Stream via WebSocket with last_seq=0
            events = []
            with client.websocket_connect(f"wss://testserver/ws/jobs/{job_id}?last_seq=0") as ws:
                while True:
                    try:
                        raw = ws.receive_text()
                    except WebSocketDisconnect:
                        break
                    ev = json.loads(raw)
                    events.append(ev)
                    if ev.get("event") == "status" and ev.get("status") in (
                        "completed",
                        "error",
                        "cancelled",
                    ):
                        break

            event_types = [e["event"] for e in events]
            assert "init" in event_types
            assert "step_update" in event_types
            assert "result" in event_types
            assert events[-1]["status"] == "completed"
    finally:
        if hasattr(app.state, "job_manager"):
            delattr(app.state, "job_manager")
