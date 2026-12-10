from __future__ import annotations

import asyncio
import io
import json
import os
import re
import signal
import sys
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.auth import SESSION_COOKIE_NAME, create_session_token, hash_pin
from app.files import downloader as downloader_mod
from app.files.downloader import FileDownloader
from app.files.vault_browser import VaultBrowser
from app.main import app
from app.system import pty_terminal as pty_terminal_mod
from app.system.services import (
    ServiceCommandError,
    ServiceManager,
    default_service_runner,
)
from app.system.telemetry import TelemetryPaths


def _configure_auth(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> str:
    monkeypatch.setattr(os, "environ", os.environ.copy())
    monkeypatch.setenv("MEWTWO_ENV_FILE", str(tmp_path / "nonexistent.env"))
    salt = "testsalt1234"
    secret = "test-session-secret-0123456789abcdef"
    monkeypatch.setenv("MEWTWO_PIN_HASH", hash_pin("123456", salt, iterations=10_000))
    monkeypatch.setenv("MEWTWO_PIN_SALT", salt)
    monkeypatch.setenv("MEWTWO_SESSION_SECRET", secret)
    return create_session_token(secret)


@pytest.fixture
def isolated_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[dict[str, object]]:
    token = _configure_auth(tmp_path, monkeypatch)

    loadavg = tmp_path / "loadavg"
    loadavg.write_text("0.42 0.35 0.28 2/500 12345\n", encoding="utf-8")

    meminfo = tmp_path / "meminfo"
    meminfo.write_text(
        "MemTotal:       16384000 kB\n"
        "MemFree:         4096000 kB\n"
        "MemAvailable:   12288000 kB\n",
        encoding="utf-8",
    )

    thermal_dir = tmp_path / "thermal"
    thermal_dir.mkdir()
    z0 = thermal_dir / "thermal_zone0"
    z0.mkdir()
    (z0 / "type").write_text("acpitz\n", encoding="utf-8")
    (z0 / "temp").write_text("25000\n", encoding="utf-8")
    z1 = thermal_dir / "thermal_zone1"
    z1.mkdir()
    (z1 / "type").write_text("x86_pkg_temp\n", encoding="utf-8")
    (z1 / "temp").write_text("51500\n", encoding="utf-8")

    usage_dir = tmp_path / "agent-usage"
    usage_dir.mkdir()
    (usage_dir / "agy-limits-old.json").write_text(
        json.dumps({"fetchedAtMs": 100, "limits": [{"title": "Old", "percent": 0.1}]}),
        encoding="utf-8",
    )
    (usage_dir / "agy-limits-new.json").write_text(
        json.dumps(
            {
                "fetchedAtMs": 200,
                "limits": [{"title": "Session", "percent": 0.55}],
                "tierLabel": "Pro",
            }
        ),
        encoding="utf-8",
    )
    (usage_dir / "claude-scan-1.json").write_text(
        json.dumps(
            {
                "scannedAtMs": 300,
                "scanDate": "2026-12-09",
                "stats": {
                    "todayPrompts": 12,
                    "todaySessions": 2,
                    "todayTotalTokens": 5000,
                    "totalPrompts": 900,
                    "totalSessions": 20,
                    "activeDays": 18,
                },
            }
        ),
        encoding="utf-8",
    )
    (usage_dir / "claude-index-1.json").write_text("{invalid", encoding="utf-8")
    (usage_dir / "claude-scan-1.lock").write_text("", encoding="utf-8")

    calls: list[list[str]] = []
    unit_states: dict[str, str] = {
        "ollama.service": "inactive",
        "postgresql.service": "active",
        "google-drive-5tb.service": "inactive",
    }

    async def fake_runner(cmd: list[str]) -> tuple[int, str, str]:
        calls.append(cmd)
        if "is-active" in cmd:
            unit = cmd[-1]
            state = unit_states.get(unit, "inactive")
            return (0 if state == "active" else 3), state, ""
        action = cmd[-2]
        unit = cmd[-1]
        if action == "start":
            unit_states[unit] = "active"
        elif action == "stop":
            unit_states[unit] = "inactive"
        elif action == "restart":
            unit_states[unit] = "active"
        return 0, "", ""

    files_root = tmp_path / "home_yg"
    files_root.mkdir()
    vault_dir = files_root / "ObsidianVault"
    vault_dir.mkdir()

    old_telemetry = getattr(app.state, "telemetry_paths", None)
    old_service = getattr(app.state, "service_manager", None)
    old_vault = getattr(app.state, "vault_browser", None)
    old_downloader = getattr(app.state, "file_downloader", None)

    app.state.telemetry_paths = TelemetryPaths(
        loadavg_path=loadavg,
        meminfo_path=meminfo,
        thermal_dir=thermal_dir,
        usage_cache_dir=usage_dir,
    )
    app.state.service_manager = ServiceManager(runner=fake_runner)
    app.state.vault_browser = VaultBrowser(vault_dir=vault_dir)
    app.state.file_downloader = FileDownloader(
        files_root=files_root, vault_dir=vault_dir
    )

    try:
        yield {
            "token": token,
            "calls": calls,
            "unit_states": unit_states,
            "files_root": files_root,
            "vault_dir": vault_dir,
            "thermal_dir": thermal_dir,
            "tmp_path": tmp_path,
        }
    finally:
        app.state.telemetry_paths = old_telemetry
        app.state.service_manager = old_service
        app.state.vault_browser = old_vault
        app.state.file_downloader = old_downloader


def _auth_client(token: str) -> TestClient:
    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE_NAME, token)
    return client


def test_all_system_vault_endpoints_require_auth(isolated_env: dict[str, object]) -> None:
    client = TestClient(app)
    assert client.get("/api/system/telemetry").status_code == 401
    assert client.get("/api/system/services").status_code == 401
    assert client.post("/api/system/services/ollama.service/start").status_code == 401
    assert client.get("/api/vault/search").status_code == 401
    assert client.get("/api/vault/read", params={"path": "note.md"}).status_code == 401
    assert client.get("/api/files/list").status_code == 401
    assert client.get("/api/files/download", params={"path": "a.txt"}).status_code == 401


def test_telemetry_parses_proc_sys_and_agent_usage(
    isolated_env: dict[str, object],
) -> None:
    client = _auth_client(str(isolated_env["token"]))
    resp = client.get("/api/system/telemetry")
    assert resp.status_code == 200
    data = resp.json()

    assert data["cpu"] == {"load_1m": 0.42, "load_5m": 0.35, "load_15m": 0.28}
    assert data["memory"]["total_mb"] == 16000.0
    assert data["memory"]["available_mb"] == 12000.0
    assert data["memory"]["used_mb"] == 4000.0
    assert data["memory"]["used_percent"] == 25.0
    assert data["thermal"] == {"temp_c": 51.5, "source": "x86_pkg_temp"}

    limits = data["agent_usage"]["limits"]
    assert limits["agy"]["fetched_at_ms"] == 200
    assert limits["agy"]["limits"][0]["title"] == "Session"
    assert limits["agy"]["plan_label"] == "Pro"

    scans = data["agent_usage"]["scans"]
    assert scans["claude"]["today_prompts"] == 12
    assert scans["claude"]["total_prompts"] == 900


def test_telemetry_thermal_fallback_when_no_x86_pkg_temp(
    isolated_env: dict[str, object],
) -> None:
    thermal_dir = isolated_env["thermal_dir"]
    assert isinstance(thermal_dir, Path)
    (thermal_dir / "thermal_zone1" / "type").write_text("pch_skylake\n", encoding="utf-8")

    client = _auth_client(str(isolated_env["token"]))
    resp = client.get("/api/system/telemetry")
    assert resp.status_code == 200
    assert resp.json()["thermal"] == {"temp_c": 51.5, "source": "pch_skylake"}


def test_services_allowlist_and_exact_commands(
    isolated_env: dict[str, object],
) -> None:
    client = _auth_client(str(isolated_env["token"]))
    calls = isolated_env["calls"]
    assert isinstance(calls, list)

    # Disallowed units
    for bad_unit in ("sshd.service", "nginx.service", "ollama", "systemd-journald.service"):
        resp = client.post(f"/api/system/services/{bad_unit}/start")
        assert resp.status_code == 403

    # Disallowed action
    resp = client.post("/api/system/services/ollama.service/enable")
    assert resp.status_code == 400

    # List initial status
    list_resp = client.get("/api/system/services")
    assert list_resp.status_code == 200
    services = {s["unit"]: s for s in list_resp.json()["services"]}
    assert services["ollama.service"]["active"] is False
    assert services["postgresql.service"]["active"] is True
    assert services["google-drive-5tb.service"]["scope"] == "user"

    # Start system service -> sudo -n /usr/bin/systemctl start ollama.service
    calls.clear()
    start_resp = client.post("/api/system/services/ollama.service/start")
    assert start_resp.status_code == 200
    assert start_resp.json()["active"] is True
    assert calls[0] == ["sudo", "-n", "/usr/bin/systemctl", "start", "ollama.service"]
    assert calls[1] == ["/usr/bin/systemctl", "is-active", "ollama.service"]

    # Stop user service -> /usr/bin/systemctl --user stop google-drive-5tb.service
    calls.clear()
    stop_resp = client.post("/api/system/services/google-drive-5tb.service/stop")
    assert stop_resp.status_code == 200
    assert stop_resp.json()["active"] is False
    assert calls[0] == [
        "/usr/bin/systemctl",
        "--user",
        "stop",
        "google-drive-5tb.service",
    ]
    assert calls[1] == [
        "/usr/bin/systemctl",
        "--user",
        "is-active",
        "google-drive-5tb.service",
    ]


def test_service_command_failure_returns_502(
    isolated_env: dict[str, object],
) -> None:
    async def failing_runner(_cmd: list[str]) -> tuple[int, str, str]:
        return 1, "", "sudo: a password is required"

    app.state.service_manager = ServiceManager(runner=failing_runner)
    client = _auth_client(str(isolated_env["token"]))
    resp = client.post("/api/system/services/postgresql.service/restart")
    assert resp.status_code == 502
    assert "password is required" in resp.json()["detail"]


def test_vault_search_and_read_filters_sensitive_and_hidden(
    isolated_env: dict[str, object],
) -> None:
    vault_dir = isolated_env["vault_dir"]
    assert isinstance(vault_dir, Path)

    (vault_dir / "02-Proyectos").mkdir()
    (vault_dir / "02-Proyectos" / "BK3-Resumen.md").write_text(
        "# BK3\nResumen ejecutivo del proyecto.\n", encoding="utf-8"
    )
    (vault_dir / "02-Proyectos" / "Credenciales-AWS.md").write_text(
        "secret", encoding="utf-8"
    )
    (vault_dir / "nordvpn-guia.md").write_text("vpn", encoding="utf-8")
    (vault_dir / "mi-token.md").write_text("tok", encoding="utf-8")
    (vault_dir / ".obsidian").mkdir()
    (vault_dir / ".obsidian" / "workspace.md").write_text("hidden", encoding="utf-8")

    client = _auth_client(str(isolated_env["token"]))

    # Empty search lists only non-sensitive, non-hidden notes
    all_resp = client.get("/api/vault/search")
    assert all_resp.status_code == 200
    paths = [item["path"] for item in all_resp.json()["results"]]
    assert paths == ["02-Proyectos/BK3-Resumen.md"]

    # Content match works
    q_resp = client.get("/api/vault/search", params={"q": "ejecutivo"})
    assert q_resp.status_code == 200
    assert len(q_resp.json()["results"]) == 1

    # Sensitive query returns empty
    sens_q = client.get("/api/vault/search", params={"q": "credenciales"})
    assert sens_q.status_code == 200
    assert sens_q.json()["results"] == []

    # Direct read of normal note succeeds
    read_ok = client.get(
        "/api/vault/read", params={"path": "02-Proyectos/BK3-Resumen.md"}
    )
    assert read_ok.status_code == 200
    assert "Resumen ejecutivo" in read_ok.json()["content"]

    # Direct read of sensitive, hidden, or traversal paths returns 403
    for blocked in (
        "02-Proyectos/Credenciales-AWS.md",
        "nordvpn-guia.md",
        "mi-token.md",
        ".obsidian/workspace.md",
        "../outside.md",
    ):
        resp = client.get("/api/vault/read", params={"path": blocked})
        assert resp.status_code == 403, f"Expected 403 for {blocked}, got {resp.status_code}"

    # Non-existent note returns 404
    assert (
        client.get("/api/vault/read", params={"path": "no-existe.md"}).status_code
        == 404
    )


def test_files_list_and_download_denylist_traversal_and_zip(
    isolated_env: dict[str, object],
) -> None:
    files_root = isolated_env["files_root"]
    vault_dir = isolated_env["vault_dir"]
    tmp_path = isolated_env["tmp_path"]
    assert isinstance(files_root, Path)
    assert isinstance(vault_dir, Path)
    assert isinstance(tmp_path, Path)

    # Create sensitive files that must be blocked
    (files_root / ".ssh").mkdir()
    (files_root / ".ssh" / "id_rsa").write_text("PRIVATE KEY", encoding="utf-8")
    (files_root / ".gnupg").mkdir()
    (files_root / ".gnupg" / "secring.gpg").write_text("GPG", encoding="utf-8")
    (files_root / ".env").write_text("SECRET=1", encoding="utf-8")
    (files_root / ".config" / "antigravity").mkdir(parents=True)
    (files_root / ".config" / "antigravity" / "mewtwo.env").write_text(
        "PIN=1", encoding="utf-8"
    )
    (files_root / ".config" / "antigravity" / "config.json").write_text(
        "{}", encoding="utf-8"
    )
    (files_root / "pin_hash").write_text("hash", encoding="utf-8")
    (vault_dir / "password-banco.md").write_text("1234", encoding="utf-8")

    # Outside file & escaping symlink
    outside = tmp_path / "outside_secret.txt"
    outside.write_text("nope", encoding="utf-8")
    (files_root / "escape_link.txt").symlink_to(outside)

    # Safe files & folder with mixed safe/sensitive contents
    docs = files_root / "Documentos"
    docs.mkdir()
    (docs / "informe.txt").write_text("Contenido del informe", encoding="utf-8")
    (docs / "sub").mkdir()
    (docs / "sub" / "datos.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (docs / "local.env").write_text("SHOULD_NOT_BE_ZIPPED", encoding="utf-8")

    client = _auth_client(str(isolated_env["token"]))

    # List root omits .ssh, .gnupg, .env, pin_hash
    list_resp = client.get("/api/files/list")
    assert list_resp.status_code == 200
    names = {entry["name"] for entry in list_resp.json()["entries"]}
    assert "Documentos" in names
    assert "ObsidianVault" in names
    assert ".ssh" not in names
    assert ".gnupg" not in names
    assert ".env" not in names
    assert "pin_hash" not in names

    # Direct list/download of denylisted & traversal paths -> 403
    assert client.get("/api/files/list", params={"path": ".ssh"}).status_code == 403
    assert client.get("/api/files/list", params={"path": ".."}).status_code == 403

    for blocked in (
        ".ssh/id_rsa",
        ".gnupg/secring.gpg",
        ".env",
        ".config/antigravity/mewtwo.env",
        ".config/antigravity/config.json",
        "pin_hash",
        "ObsidianVault/password-banco.md",
        "Documentos/local.env",
        "../outside_secret.txt",
        "escape_link.txt",
    ):
        resp = client.get("/api/files/download", params={"path": blocked})
        assert resp.status_code == 403, f"Expected 403 for {blocked}, got {resp.status_code}"

    # Single file download
    file_resp = client.get(
        "/api/files/download", params={"path": "Documentos/informe.txt"}
    )
    assert file_resp.status_code == 200
    assert file_resp.content == b"Contenido del informe"
    assert "informe.txt" in file_resp.headers["content-disposition"]

    # Directory .zip download streams valid zip and omits local.env
    zip_resp = client.get("/api/files/download", params={"path": "Documentos"})
    assert zip_resp.status_code == 200
    assert zip_resp.headers["content-type"] == "application/zip"
    assert "Documentos.zip" in zip_resp.headers["content-disposition"]

    with zipfile.ZipFile(io.BytesIO(zip_resp.content), "r") as zf:
        archived = set(zf.namelist())
        assert archived == {"informe.txt", "sub/datos.csv"}
        assert zf.read("informe.txt") == b"Contenido del informe"


def test_vault_symlink_to_sensitive_or_hidden_note_is_blocked(
    isolated_env: dict[str, object],
) -> None:
    vault_dir = isolated_env["vault_dir"]
    assert isinstance(vault_dir, Path)

    (vault_dir / "Credenciales-AWS.md").write_text("AKIA_SECRET_KEY", encoding="utf-8")
    (vault_dir / ".obsidian").mkdir()
    (vault_dir / ".obsidian" / "workspace.md").write_text("hidden_data", encoding="utf-8")
    (vault_dir / "nota-normal.md").write_text("contenido publico", encoding="utf-8")

    # Symlinks with innocent names pointing to sensitive/hidden notes inside vault
    (vault_dir / "innocent.md").symlink_to(vault_dir / "Credenciales-AWS.md")
    (vault_dir / "hidden-link.md").symlink_to(vault_dir / ".obsidian" / "workspace.md")

    client = _auth_client(str(isolated_env["token"]))

    search_all = client.get("/api/vault/search")
    assert search_all.status_code == 200
    assert [r["path"] for r in search_all.json()["results"]] == ["nota-normal.md"]

    search_secret = client.get("/api/vault/search", params={"q": "AKIA_SECRET_KEY"})
    assert search_secret.status_code == 200
    assert search_secret.json()["results"] == []

    assert client.get("/api/vault/read", params={"path": "innocent.md"}).status_code == 403
    assert (
        client.get("/api/vault/read", params={"path": "hidden-link.md"}).status_code == 403
    )


def test_download_rejects_root_dir_and_denylisted_symlink_and_spills_zip(
    isolated_env: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    files_root = isolated_env["files_root"]
    assert isinstance(files_root, Path)

    docs = files_root / "Docs"
    docs.mkdir()
    big_text = "linea de prueba 0123456789\n" * 100
    (docs / "grande.txt").write_text(big_text, encoding="utf-8")
    # Symlink named .env pointing to a safe file must still be hidden/blocked
    (docs / "secret.env").symlink_to(docs / "grande.txt")

    client = _auth_client(str(isolated_env["token"]))

    # Downloading files_root itself (".") must be rejected
    assert client.get("/api/files/download", params={"path": "."}).status_code == 400

    # List & download must omit denylisted symlink name even if target is safe
    listed = client.get("/api/files/list", params={"path": "Docs"}).json()["entries"]
    assert [e["name"] for e in listed] == ["grande.txt"]
    assert (
        client.get("/api/files/download", params={"path": "Docs/secret.env"}).status_code
        == 403
    )

    # Force SpooledTemporaryFile to spill to disk (max_size=128 bytes)
    monkeypatch.setattr(downloader_mod, "ZIP_SPOOL_MAX_BYTES", 128)
    zip_resp = client.get("/api/files/download", params={"path": "Docs"})
    assert zip_resp.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_resp.content), "r") as zf:
        assert zf.namelist() == ["grande.txt"]
        assert zf.read("grande.txt").decode("utf-8") == big_text


@pytest.mark.anyio
async def test_default_service_runner_exec_and_timeout() -> None:
    rc, stdout, stderr = await default_service_runner(
        [sys.executable, "-c", "print('active')"]
    )
    assert rc == 0
    assert stdout == "active"
    assert stderr == ""

    with pytest.raises(ServiceCommandError, match="Timeout"):
        await default_service_runner(
            [sys.executable, "-c", "import time; time.sleep(5)"],
            timeout=0.05,
        )


def test_list_services_command_error_returns_502(
    isolated_env: dict[str, object],
) -> None:
    async def timeout_runner(cmd: list[str]) -> tuple[int, str, str]:
        raise ServiceCommandError(f"Timeout ejecutando {' '.join(cmd)}")

    app.state.service_manager = ServiceManager(runner=timeout_runner)
    client = _auth_client(str(isolated_env["token"]))
    resp = client.get("/api/system/services")
    assert resp.status_code == 502
    assert "Timeout ejecutando" in resp.json()["detail"]


def test_non_dotted_env_files_blocked_in_list_and_download(
    isolated_env: dict[str, object],
) -> None:
    files_root = isolated_env["files_root"]
    assert isinstance(files_root, Path)

    (files_root / ".envrc").write_text("export FOO=bar", encoding="utf-8")
    (files_root / ".env_backup").write_text("SECRET=1", encoding="utf-8")
    (files_root / ".env-local").write_text("TOKEN=abc", encoding="utf-8")
    env_dir = files_root / ".env_secrets"
    env_dir.mkdir()
    (env_dir / "note.txt").write_text("hidden", encoding="utf-8")

    docs = files_root / "Docs"
    docs.mkdir()
    (docs / ".envrc").write_text("export BAZ=qux", encoding="utf-8")
    (docs / ".env_backup").write_text("SECRET=2", encoding="utf-8")
    (docs / "environment.txt").write_text("safe env doc", encoding="utf-8")

    client = _auth_client(str(isolated_env["token"]))

    root_entries = {
        e["name"] for e in client.get("/api/files/list").json()["entries"]
    }
    assert ".envrc" not in root_entries
    assert ".env_backup" not in root_entries
    assert ".env-local" not in root_entries
    assert ".env_secrets" not in root_entries
    assert "Docs" in root_entries

    docs_entries = {
        e["name"]
        for e in client.get("/api/files/list", params={"path": "Docs"}).json()[
            "entries"
        ]
    }
    assert docs_entries == {"environment.txt"}

    assert (
        client.get("/api/files/list", params={"path": ".env_secrets"}).status_code
        == 403
    )

    for blocked in (
        ".envrc",
        ".env_backup",
        ".env-local",
        ".env_secrets/note.txt",
        "Docs/.envrc",
        "Docs/.env_backup",
    ):
        resp = client.get("/api/files/download", params={"path": blocked})
        assert resp.status_code == 403, f"Expected 403 for {blocked}, got {resp.status_code}"

    zip_resp = client.get("/api/files/download", params={"path": "Docs"})
    assert zip_resp.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_resp.content), "r") as zf:
        assert zf.namelist() == ["environment.txt"]


def _is_pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _recv_until(ws: object, substring: str, max_reads: int = 100) -> str:
    buf = ""
    for _ in range(max_reads):
        chunk = ws.receive_text()  # type: ignore[attr-defined]
        buf += chunk
        if substring in buf:
            return buf
    raise AssertionError(f"Timed out waiting for {substring!r} in PTY output: {buf!r}")


def _recv_until_regex(ws: object, pattern: str, max_reads: int = 100) -> re.Match[str]:
    buf = ""
    for _ in range(max_reads):
        chunk = ws.receive_text()  # type: ignore[attr-defined]
        buf += chunk
        match = re.search(pattern, buf)
        if match is not None:
            return match
    raise AssertionError(
        f"Timed out waiting for regex {pattern!r} in PTY output: {buf!r}"
    )


def test_ws_terminal_requires_valid_cookie(isolated_env: dict[str, object]) -> None:
    token = str(isolated_env["token"])
    client = TestClient(app, base_url="https://testserver")

    # Missing cookie -> rejected (1008)
    with pytest.raises(WebSocketDisconnect) as exc_missing, client.websocket_connect(
        "/ws/terminal"
    ):
        pass
    assert exc_missing.value.code == 1008

    # Query-string token ONLY (no cookie) -> rejected (1008)
    with pytest.raises(WebSocketDisconnect) as exc_qs, client.websocket_connect(
        f"/ws/terminal?token={token}"
    ):
        pass
    assert exc_qs.value.code == 1008

    # Invalid cookie -> rejected (1008)
    client.cookies.set(SESSION_COOKIE_NAME, "bad.token")
    with pytest.raises(WebSocketDisconnect) as exc_bad, client.websocket_connect(
        "/ws/terminal"
    ):
        pass
    assert exc_bad.value.code == 1008


def test_ws_terminal_interactive_io_resize_ping_and_cleanup(
    isolated_env: dict[str, object],
) -> None:
    client = _auth_client(str(isolated_env["token"]))
    shell_pid: int | None = None

    with client.websocket_connect("/ws/terminal") as ws:
        # 1. Ping -> Pong
        ws.send_json({"type": "ping"})
        pong_buf = _recv_until(ws, '"pong"')
        assert '"type":"pong"' in pong_buf or '"type": "pong"' in pong_buf

        # 2. Interactive command I/O via JSON input (split literal so PTY echo doesn't match)
        ws.send_json({"type": "input", "data": 'echo "hello""_pty"\n'})
        out = _recv_until(ws, "hello_pty")
        assert "hello_pty" in out

        # 3. Fallback raw text input
        ws.send_text('echo "raw_pty""_ok"\n')
        out_raw = _recv_until(ws, "raw_pty_ok")
        assert "raw_pty_ok" in out_raw

        # 4. Resize event updates TIOCSWINSZ (verified with stty size)
        ws.send_json({"type": "resize", "cols": 120, "rows": 40})
        ws.send_json({"type": "input", "data": "stty size\n"})
        size_out = _recv_until(ws, "40 120")
        assert "40 120" in size_out

        # 5. Out-of-range resize is clamped to [1, 500]
        ws.send_json({"type": "resize", "cols": 999, "rows": 0})
        ws.send_json({"type": "input", "data": "stty size\n"})
        clamped_out = _recv_until(ws, "1 500")
        assert "1 500" in clamped_out

        # 6. Capture shell PID to verify zero orphan processes after disconnect
        ws.send_json({"type": "input", "data": "echo SHELL_PID=$$\n"})
        pid_match = _recv_until_regex(ws, r"SHELL_PID=(\d+)")
        shell_pid = int(pid_match.group(1))
        assert _is_pid_alive(shell_pid)

    assert shell_pid is not None
    # Give a brief grace window if kernel/event-loop cleanup is still finishing
    deadline = time.monotonic() + 2.0
    while _is_pid_alive(shell_pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _is_pid_alive(shell_pid)


def test_ws_terminal_shell_exit_closes_websocket_cleanly(
    isolated_env: dict[str, object],
) -> None:
    client = _auth_client(str(isolated_env["token"]))
    with client.websocket_connect("/ws/terminal") as ws:
        ws.send_json({"type": "input", "data": "echo SHELL_PID=$$\n"})
        pid_match = _recv_until_regex(ws, r"SHELL_PID=(\d+)")
        shell_pid = int(pid_match.group(1))

        ws.send_json({"type": "input", "data": "exit 0\n"})
        # Drain until server closes the WebSocket
        with pytest.raises(WebSocketDisconnect):
            for _ in range(100):
                ws.receive_text()

    deadline = time.monotonic() + 2.0
    while _is_pid_alive(shell_pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _is_pid_alive(shell_pid)


def test_ws_terminal_kills_pgid_child_trapping_sigterm_on_disconnect(
    isolated_env: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pty_terminal_mod, "TERMINATE_TIMEOUT", 0.2)
    client = _auth_client(str(isolated_env["token"]))
    shell_pid: int | None = None
    child_pid: int | None = None

    with client.websocket_connect("/ws/terminal") as ws:
        ws.send_json({"type": "input", "data": "echo SHELL_PID=$$\n"})
        shell_pid = int(_recv_until_regex(ws, r"SHELL_PID=(\d+)").group(1))

        # Disable job control so the background child stays in the shell's PGID,
        # and trap both SIGTERM and SIGHUP so it survives leader exit until SIGKILL.
        ws.send_json({"type": "input", "data": "set +m\n"})
        cmd = (
            f"{sys.executable} -c "
            '"import os, signal, time; '
            "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "signal.signal(signal.SIGHUP, signal.SIG_IGN); "
            "print('CHILD_' f'PID={os.getpid()} CHILD_PGID={os.getpgrp()}', flush=True); "
            'time.sleep(60)" &\n'
        )
        ws.send_json({"type": "input", "data": cmd})
        match = _recv_until_regex(ws, r"CHILD_PID=(\d+) CHILD_PGID=(\d+)")
        child_pid = int(match.group(1))
        child_pgid = int(match.group(2))

        assert child_pgid == shell_pid
        assert _is_pid_alive(child_pid)

    assert shell_pid is not None
    assert child_pid is not None
    deadline = time.monotonic() + 2.0
    while (_is_pid_alive(shell_pid) or _is_pid_alive(child_pid)) and (
        time.monotonic() < deadline
    ):
        time.sleep(0.05)
    assert not _is_pid_alive(shell_pid)
    assert not _is_pid_alive(child_pid)


def test_ws_terminal_kills_leader_trapping_sigterm_on_disconnect(
    isolated_env: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pty_terminal_mod, "TERMINATE_TIMEOUT", 0.2)
    client = _auth_client(str(isolated_env["token"]))
    leader_pid: int | None = None

    with client.websocket_connect("/ws/terminal") as ws:
        cmd = (
            f"exec {sys.executable} -c "
            '"import os, signal, time; '
            "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "signal.signal(signal.SIGHUP, signal.SIG_IGN); "
            "print('LEADER_' f'PID={os.getpid()}', flush=True); "
            'time.sleep(60)"\n'
        )
        ws.send_json({"type": "input", "data": cmd})
        leader_pid = int(_recv_until_regex(ws, r"LEADER_PID=(\d+)").group(1))
        assert _is_pid_alive(leader_pid)

    assert leader_pid is not None
    deadline = time.monotonic() + 2.0
    while _is_pid_alive(leader_pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _is_pid_alive(leader_pid)


@pytest.mark.anyio
async def test_terminate_process_group_skips_sigterm_when_already_reaped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    killpg_calls: list[tuple[int, int]] = []

    def fake_killpg(pgid: int, sig: int) -> None:
        killpg_calls.append((pgid, sig))
        raise ProcessLookupError

    monkeypatch.setattr(pty_terminal_mod.os, "killpg", fake_killpg)

    class AlreadyReapedProc:
        pid = 424242
        returncode = 0

        async def wait(self) -> int:
            return 0

    await pty_terminal_mod._terminate_process_group(AlreadyReapedProc())  # type: ignore[arg-type]
    assert killpg_calls == [(424242, 0)]
    assert all(sig != signal.SIGTERM for _, sig in killpg_calls)


def test_ws_terminal_kills_detached_pgid_child_when_leader_exits_first(
    isolated_env: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pty_terminal_mod, "TERMINATE_TIMEOUT", 0.2)
    tmp_path = isolated_env["tmp_path"]
    assert isinstance(tmp_path, Path)
    pid_file = tmp_path / "detached_child.pid"

    client = _auth_client(str(isolated_env["token"]))
    shell_pid: int | None = None
    child_pid: int | None = None

    with client.websocket_connect("/ws/terminal") as ws:
        ws.send_json({"type": "input", "data": "echo SHELL_PID=$$\n"})
        shell_pid = int(_recv_until_regex(ws, r"SHELL_PID=(\d+)").group(1))

        ws.send_json({"type": "input", "data": "set +m\n"})
        cmd = (
            f"{sys.executable} -c "
            '"import os, signal, time; '
            "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "signal.signal(signal.SIGHUP, signal.SIG_IGN); "
            f"open({str(pid_file)!r}, 'w').write(f'{{os.getpid()}} {{os.getpgrp()}}'); "
            'time.sleep(60)" >/dev/null 2>&1 </dev/null &\n'
        )
        ws.send_json({"type": "input", "data": cmd})

        deadline = time.monotonic() + 2.0
        parts: list[str] = []
        while time.monotonic() < deadline:
            if pid_file.exists():
                parts = pid_file.read_text(encoding="utf-8").strip().split()
                if len(parts) == 2:
                    break
            time.sleep(0.02)

        assert len(parts) == 2
        child_pid, child_pgid = int(parts[0]), int(parts[1])
        assert child_pgid == shell_pid
        assert _is_pid_alive(child_pid)

        # Leader closes its PTY fds and exits 0 before WS disconnects
        ws.send_json({"type": "input", "data": "exit 0\n"})
        with pytest.raises(WebSocketDisconnect):
            for _ in range(100):
                ws.receive_text()

    assert shell_pid is not None
    assert child_pid is not None
    deadline = time.monotonic() + 2.0
    while (_is_pid_alive(shell_pid) or _is_pid_alive(child_pid)) and (
        time.monotonic() < deadline
    ):
        time.sleep(0.05)
    assert not _is_pid_alive(shell_pid)
    assert not _is_pid_alive(child_pid)


@pytest.mark.anyio
async def test_terminate_process_group_sends_sigkill_when_cancelled_mid_grace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pty_terminal_mod, "TERMINATE_TIMEOUT", 1.0)
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        (
            "import signal, time; "
            "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "print('ready', flush=True); "
            "time.sleep(60)"
        ),
        stdout=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    assert proc.stdout is not None
    line = await proc.stdout.readline()
    assert line.strip() == b"ready"

    term_task = asyncio.create_task(pty_terminal_mod._terminate_process_group(proc))
    await asyncio.sleep(0.05)
    term_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await term_task

    try:
        await asyncio.wait_for(proc.wait(), timeout=2.0)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()

    assert proc.returncode == -signal.SIGKILL


@pytest.mark.anyio
async def test_terminate_process_group_kills_surviving_pgid_when_already_reaped(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pty_terminal_mod, "TERMINATE_TIMEOUT", 0.2)
    pid_file = tmp_path / "surviving_child.pid"

    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        (
            "import os, signal, subprocess, sys, time; "
            "child = subprocess.Popen("
            "[sys.executable, '-c', "
            "\"import os, signal, time; "
            "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            f"open({str(pid_file)!r}, 'w').write(str(os.getpid())); "
            "time.sleep(60)\"], "
            "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)"
        ),
        start_new_session=True,
    )
    await asyncio.wait_for(proc.wait(), timeout=2.0)
    assert proc.returncode == 0

    deadline = time.monotonic() + 2.0
    child_pid: int | None = None
    while time.monotonic() < deadline:
        if pid_file.exists():
            raw = pid_file.read_text(encoding="utf-8").strip()
            if raw.isdigit():
                child_pid = int(raw)
                break
        await asyncio.sleep(0.02)

    assert child_pid is not None
    assert _is_pid_alive(child_pid)

    try:
        await pty_terminal_mod._terminate_process_group(proc)
        kill_deadline = time.monotonic() + 2.0
        while _is_pid_alive(child_pid) and time.monotonic() < kill_deadline:
            await asyncio.sleep(0.05)
        assert not _is_pid_alive(child_pid)
    finally:
        if _is_pid_alive(child_pid):
            os.kill(child_pid, signal.SIGKILL)


@pytest.mark.anyio
async def test_run_pty_websocket_kills_pgid_when_cancelled_during_task_gather(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pty_terminal_mod, "TERMINATE_TIMEOUT", 0.2)
    ws = AsyncMock()
    ws.accept = AsyncMock()
    ws.close = AsyncMock()

    sent_cmd = False

    async def hang_recv() -> dict[str, str]:
        nonlocal sent_cmd
        if not sent_cmd:
            sent_cmd = True
            cmd = (
                f"exec {sys.executable} -c "
                '"import os, signal, time; '
                "signal.signal(signal.SIGHUP, signal.SIG_IGN); "
                "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                "print('CANCEL_' f'PID={os.getpid()}', flush=True); "
                'time.sleep(60)"\n'
            )
            return {"type": "websocket.receive", "text": cmd}
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            await asyncio.sleep(0.05)
            raise
        return {"type": "websocket.disconnect"}

    ws.receive = hang_recv
    target_pid: int | None = None
    buf = ""

    async def capture_send(text: str) -> None:
        nonlocal target_pid, buf
        buf += text
        match = re.search(r"CANCEL_PID=(\d+)", buf)
        if match:
            target_pid = int(match.group(1))

    ws.send_text = capture_send

    task = asyncio.create_task(
        pty_terminal_mod.run_pty_websocket(ws, shell="/bin/bash")
    )
    deadline = time.monotonic() + 2.0
    while target_pid is None and time.monotonic() < deadline:
        await asyncio.sleep(0.02)

    assert target_pid is not None
    assert _is_pid_alive(target_pid)

    task.cancel()
    await asyncio.sleep(0.01)
    task.cancel()  # Cancel again while finally: is awaiting gather()
    with pytest.raises(asyncio.CancelledError):
        await task

    try:
        kill_deadline = time.monotonic() + 2.0
        while _is_pid_alive(target_pid) and time.monotonic() < kill_deadline:
            await asyncio.sleep(0.05)
        assert not _is_pid_alive(target_pid)
    finally:
        if _is_pid_alive(target_pid):
            os.kill(target_pid, signal.SIGKILL)
