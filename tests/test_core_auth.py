import hashlib
import os
import re
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from typing import Self

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.auth import (
    LOCKOUT_SECONDS,
    MAX_FAILED_ATTEMPTS,
    SESSION_COOKIE_NAME,
    create_session_token,
    hash_pin,
    rate_limiter,
    verify_pin,
    verify_session_token,
)
from app.config import get_settings
from app.main import app
from app.security import resolve_safe_path


@pytest.fixture(autouse=True)
def _reset_rate_limiter() -> None:
    rate_limiter.reset()


def _configure_auth_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    pin: str = "123456",
    salt: str = "testsalt1234",
    secret: str = "test-session-secret-0123456789abcdef",
    legacy_sha256: bool = False,
) -> str:
    monkeypatch.setattr(os, "environ", os.environ.copy())
    empty_env = tmp_path / "nonexistent.env"
    monkeypatch.setenv("MEWTWO_ENV_FILE", str(empty_env))
    if legacy_sha256:
        pin_hash = hashlib.sha256((pin + salt).encode("utf-8")).hexdigest()
    else:
        pin_hash = hash_pin(pin, salt, iterations=10_000)
    monkeypatch.setenv("MEWTWO_PIN_HASH", pin_hash)
    monkeypatch.setenv("MEWTWO_PIN_SALT", salt)
    monkeypatch.setenv("MEWTWO_SESSION_SECRET", secret)
    return secret


def test_health_endpoint() -> None:
    client = TestClient(app)
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_path_allows_valid_nested_paths(tmp_path: Path) -> None:
    base_dir = tmp_path / "uploads"
    base_dir.mkdir()
    nested = base_dir / "nested" / "file.txt"
    nested.parent.mkdir(parents=True)
    nested.write_text("ok", encoding="utf-8")

    assert resolve_safe_path(base_dir, "nested/file.txt") == nested.resolve()
    assert (
        resolve_safe_path(base_dir, "nested/future.txt")
        == (base_dir / "nested" / "future.txt").resolve()
    )
    assert resolve_safe_path(base_dir, ".") == base_dir.resolve()
    assert resolve_safe_path(base_dir, "") == base_dir.resolve()


def test_path_rejects_parent_traversal_and_absolute_paths(tmp_path: Path) -> None:
    base_dir = tmp_path / "uploads"
    base_dir.mkdir()

    with pytest.raises(PermissionError):
        resolve_safe_path(base_dir, "../secret.txt")

    with pytest.raises(PermissionError):
        resolve_safe_path(base_dir, "a/../../secret.txt")

    with pytest.raises(PermissionError):
        resolve_safe_path(base_dir, "/etc/passwd")


def test_path_rejects_sibling_prefix_bypass(tmp_path: Path) -> None:
    base_dir = tmp_path / "uploads"
    evil_dir = tmp_path / "uploads_evil"
    base_dir.mkdir()
    evil_dir.mkdir()
    evil_file = evil_dir / "payload.txt"
    evil_file.write_text("pwn", encoding="utf-8")

    with pytest.raises(PermissionError):
        resolve_safe_path(base_dir, "../uploads_evil/payload.txt")


def test_path_rejects_escaping_symlinks_and_allows_internal_symlinks(
    tmp_path: Path,
) -> None:
    base_dir = tmp_path / "uploads"
    outside_dir = tmp_path / "outside"
    base_dir.mkdir()
    outside_dir.mkdir()

    outside_file = outside_dir / "secret.txt"
    outside_file.write_text("secret", encoding="utf-8")

    escaping_link = base_dir / "escape_link"
    escaping_link.symlink_to(outside_file)

    broken_escaping_link = base_dir / "broken_escape_link"
    broken_escaping_link.symlink_to(outside_dir / "nonexistent.txt")

    with pytest.raises(PermissionError):
        resolve_safe_path(base_dir, "escape_link")

    with pytest.raises(PermissionError):
        resolve_safe_path(base_dir, "broken_escape_link")

    internal_target = base_dir / "real.txt"
    internal_target.write_text("safe", encoding="utf-8")
    internal_link = base_dir / "safe_link"
    internal_link.symlink_to(internal_target)

    assert resolve_safe_path(base_dir, "safe_link") == internal_target.resolve()


def test_path_rejects_null_bytes(tmp_path: Path) -> None:
    base_dir = tmp_path / "uploads"
    base_dir.mkdir()

    with pytest.raises(PermissionError):
        resolve_safe_path(base_dir, "file\x00.txt")


def test_config_defaults_and_env_file_loading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "environ", os.environ.copy())
    env_file = tmp_path / "mewtwo.env"
    env_file.write_text(
        "# comment\n"
        "MEWTWO_PORT=7699\n"
        'MEWTWO_HOST="127.0.0.1"\n'
        "MEWTWO_QUOTED_INNER='\"kept\"'\n"
        f"MEWTWO_BASE_DIR={tmp_path}\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("MEWTWO_ENV_FILE", str(env_file))
    monkeypatch.delenv("MEWTWO_HOST", raising=False)
    monkeypatch.delenv("MEWTWO_PORT", raising=False)
    monkeypatch.delenv("MEWTWO_BASE_DIR", raising=False)
    monkeypatch.delenv("MEWTWO_QUOTED_INNER", raising=False)

    settings = get_settings()
    assert settings.host == "127.0.0.1"
    assert settings.port == 7699
    assert settings.base_dir == tmp_path.resolve()
    assert os.environ["MEWTWO_QUOTED_INNER"] == '"kept"'

    # Explicit env var must take precedence over env file
    monkeypatch.setenv("MEWTWO_PORT", "7682")
    assert get_settings().port == 7682


def test_config_zero_config_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "environ", {})
    monkeypatch.setenv("MEWTWO_ENV_FILE", str(tmp_path / "missing.env"))
    monkeypatch.setenv("MEWTWO_HOST", "")
    monkeypatch.setenv("MEWTWO_PORT", "")
    monkeypatch.setenv("MEWTWO_BASE_DIR", "")

    settings = get_settings()
    assert settings.host == "127.0.0.1"
    assert settings.port == 7682
    assert settings.base_dir == Path.cwd().resolve()
    assert settings.pin_hash == ""
    assert settings.pin_salt == ""
    assert settings.session_secret == ""
    assert settings.telegram_bot_token == ""
    assert settings.telegram_chat_id == ""
    assert settings.sabor_base_url == ""
    assert settings.remote_api_secret == ""


def test_verify_pin_pbkdf2_and_legacy_sha256() -> None:
    salt = "abcdef12"
    pbkdf2_hash = hash_pin("987654", salt, iterations=10_000)
    assert verify_pin("987654", pbkdf2_hash, salt) is True
    assert verify_pin("000000", pbkdf2_hash, salt) is False
    assert verify_pin("", pbkdf2_hash, salt) is False
    assert verify_pin("987654", "", salt) is False

    legacy_hash = hashlib.sha256(("987654" + salt).encode("utf-8")).hexdigest()
    assert verify_pin("987654", legacy_hash, salt) is True
    assert verify_pin("wrong", legacy_hash, salt) is False


def test_session_token_creation_and_verification() -> None:
    secret = "super-secret-key"
    token = create_session_token(secret)
    assert verify_session_token(token, secret) is True
    assert verify_session_token(token, "wrong-secret") is False
    assert verify_session_token(token + "tamper", secret) is False
    assert verify_session_token("café.deadbeef", secret) is False
    assert verify_session_token(None, secret) is False

    expired = create_session_token(secret, ttl_seconds=-10)
    assert verify_session_token(expired, secret) is False


def test_verify_session_token_rejects_non_ascii_signature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = _configure_auth_env(tmp_path, monkeypatch)
    assert verify_session_token("abc.café", secret) is False

    client = TestClient(app, base_url="https://testserver")
    resp = client.get(
        "/api/auth/me",
        headers=[(b"cookie", f"{SESSION_COOKIE_NAME}=abc.caf\xe9".encode("latin-1"))],
    )
    assert resp.status_code == 401


def test_login_cookie_flags_me_and_logout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure_auth_env(tmp_path, monkeypatch, pin="246810", legacy_sha256=True)

    client = TestClient(app, base_url="https://testserver")
    resp = client.post("/api/auth/login", json={"pin": "246810"})
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}

    set_cookie = resp.headers.get("set-cookie", "").lower()
    assert f"{SESSION_COOKIE_NAME}=" in set_cookie
    assert "httponly" in set_cookie
    assert "secure" in set_cookie
    assert "samesite=strict" in set_cookie

    me_resp = client.get("/api/auth/me")
    assert me_resp.status_code == 200
    assert me_resp.json() == {"authenticated": True, "user": "yg"}

    logout_resp = client.post("/api/auth/logout")
    assert logout_resp.status_code == 200
    assert client.get("/api/auth/me").status_code == 401


def test_login_rate_limit_lockout_and_alert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure_auth_env(tmp_path, monkeypatch, pin="112233")
    alerts: list[str] = []
    monkeypatch.setattr("app.main.send_lockout_alert", lambda ip: alerts.append(ip))

    client = TestClient(app, base_url="https://testserver")

    for _ in range(MAX_FAILED_ATTEMPTS - 1):
        resp = client.post("/api/auth/login", json={"pin": "000000"})
        assert resp.status_code == 401

    assert alerts == []

    # 8th failure triggers 900s lockout (429) and exactly one alert
    resp8 = client.post("/api/auth/login", json={"pin": "000000"})
    assert resp8.status_code == 429
    assert resp8.headers.get("retry-after") == str(LOCKOUT_SECONDS)
    assert len(alerts) == 1

    # Subsequent attempt while locked still returns 429 (even with valid PIN) without re-alerting
    resp9 = client.post("/api/auth/login", json={"pin": "112233"})
    assert resp9.status_code == 429
    assert len(alerts) == 1


def test_require_auth_rejects_missing_invalid_and_query_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = _configure_auth_env(tmp_path, monkeypatch)
    valid_token = create_session_token(secret)

    client = TestClient(app, base_url="https://testserver")
    assert client.get("/api/auth/me").status_code == 401
    assert client.get(f"/api/auth/me?token={valid_token}").status_code == 401
    client.cookies.set(SESSION_COOKIE_NAME, "invalid.token")
    assert client.get("/api/auth/me").status_code == 401


def test_require_ws_auth_cookie_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = _configure_auth_env(tmp_path, monkeypatch)
    valid_token = create_session_token(secret)

    client = TestClient(app, base_url="https://testserver")

    # Missing cookie -> rejected
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws/ping"):
        pass

    # Query-string token ONLY (no cookie) -> rejected
    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect(f"/ws/ping?token={valid_token}"),
    ):
        pass

    # Invalid cookie -> rejected
    client.cookies.set(SESSION_COOKIE_NAME, "bad.sig")
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws/ping"):
        pass

    # Valid cookie -> accepted
    client.cookies.set(SESSION_COOKIE_NAME, valid_token)
    with client.websocket_connect("/ws/ping") as ws:
        data = ws.receive_json()
        assert data == {"status": "ok", "user": "yg"}


def test_notify_telegram_has_no_hardcoded_token_and_reads_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script_path = Path("/home/yg/.local/bin/notify-telegram")
    assert script_path.is_file()
    source = script_path.read_text(encoding="utf-8")

    # Ensure no hardcoded Telegram bot token literal exists in source
    assert not re.search(r"\d{8,}:[A-Za-z0-9_-]{20,}", source)
    assert 'TOKEN = "' not in source

    loader = SourceFileLoader("notify_telegram_mod", str(script_path))
    spec = spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = module_from_spec(spec)
    loader.exec_module(mod)

    monkeypatch.setattr(os, "environ", os.environ.copy())
    env_file = tmp_path / "mewtwo.env"
    env_file.write_text(
        "TELEGRAM_BOT_TOKEN=env-file-token\nTELEGRAM_CHAT_ID=123456\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("MEWTWO_ENV_FILE", str(env_file))
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)

    token, chat_id = mod.load_telegram_config()
    assert token == "env-file-token"
    assert chat_id == "123456"

    # Explicit os.environ overrides mewtwo.env
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "override-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "999999")
    assert mod.load_telegram_config() == ("override-token", "999999")


def test_rate_limiter_resets_after_lockout_expiry() -> None:
    from app.auth import LoginRateLimiter

    limiter = LoginRateLimiter(max_attempts=2, lockout_seconds=60)
    assert limiter.record_failure("10.0.0.1", now=100.0) == (False, 1)
    assert limiter.record_failure("10.0.0.1", now=101.0) == (True, 2)
    assert limiter.check_locked("10.0.0.1", now=120.0) == (True, 41)
    # After expiry, calling record_failure directly resets the old lockout count
    assert limiter.record_failure("10.0.0.1", now=162.0) == (False, 1)
    assert limiter.check_locked("10.0.0.1", now=162.0) == (False, 0)


def test_send_lockout_alert_spawns_subprocess(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    from app import auth

    out_file = tmp_path / "alert.txt"
    fake_bin = tmp_path / "notify-telegram"
    fake_bin.write_text(
        f"#!/bin/sh\nprintf '%s' \"$1\" > {out_file}\n",
        encoding="utf-8",
    )
    fake_bin.chmod(0o755)
    monkeypatch.setattr(auth, "NOTIFY_TELEGRAM_BIN", fake_bin)

    auth.send_lockout_alert("192.0.2.10")
    for _ in range(30):
        if out_file.is_file():
            break
        time.sleep(0.05)

    assert out_file.is_file()
    content = out_file.read_text(encoding="utf-8")
    assert "192.0.2.10" in content
    assert str(LOCKOUT_SECONDS) in content


def test_notify_telegram_send_file_reads_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    script_path = Path("/home/yg/.local/bin/notify-telegram")
    loader = SourceFileLoader("notify_telegram_file_mod", str(script_path))
    spec = spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = module_from_spec(spec)
    loader.exec_module(mod)

    monkeypatch.setattr(os, "environ", os.environ.copy())
    monkeypatch.setenv("MEWTWO_ENV_FILE", str(tmp_path / "missing.env"))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "env-token-for-file")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "555666")

    sample = tmp_path / "hello.txt"
    sample.write_text("hello mewtwo", encoding="utf-8")

    captured: dict[str, object] = {}

    class _FakeResp:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps({"ok": True}).encode("utf-8")

    def _fake_urlopen(req: object, timeout: int = 30) -> _FakeResp:
        captured["url"] = getattr(req, "full_url", "")
        captured["data"] = getattr(req, "data", b"")
        return _FakeResp()

    monkeypatch.setattr(mod.urllib.request, "urlopen", _fake_urlopen)
    res = mod.send_file(str(sample), caption="test caption")
    assert res == {"ok": True}
    assert "env-token-for-file/sendDocument" in str(captured["url"])
    assert isinstance(captured["data"], (bytes, bytearray))
    assert b"hello mewtwo" in bytes(captured["data"])
