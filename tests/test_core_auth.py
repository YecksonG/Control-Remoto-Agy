import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.security import resolve_safe_path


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
    assert resolve_safe_path(base_dir, "nested/future.txt") == (base_dir / "nested" / "future.txt").resolve()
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


def test_path_rejects_escaping_symlinks_and_allows_internal_symlinks(tmp_path: Path) -> None:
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
