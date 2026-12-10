import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.auth import hash_pin, rate_limiter
from app.main import app
from app.runner.conversations import ConversationStore


@pytest.fixture(autouse=True)
def _reset_rate_limiter() -> None:
    rate_limiter.reset()


def test_conversations_persistence_endpoints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "environ", os.environ.copy())
    monkeypatch.setenv("MEWTWO_ENV_FILE", str(tmp_path / "nonexistent.env"))
    monkeypatch.setenv("MEWTWO_BASE_DIR", str(tmp_path))
    conv_file = tmp_path / "conversations.json"
    monkeypatch.setenv("MEWTWO_CONVERSATIONS_FILE", str(conv_file))
    salt = "convsalt12"
    monkeypatch.setenv("MEWTWO_PIN_HASH", hash_pin("123456", salt, iterations=10_000))
    monkeypatch.setenv("MEWTWO_PIN_SALT", salt)
    monkeypatch.setenv("MEWTWO_SESSION_SECRET", "conv-secret-0123456789abcdef012345")

    app.state.conversation_store = ConversationStore(conv_file)

    with TestClient(app, base_url="https://testserver") as client:
        login = client.post("/api/auth/login", json={"pin": "123456"})
        assert login.status_code == 200

        res_empty = client.get("/api/conversations")
        assert res_empty.status_code == 200
        assert res_empty.json() == {"conversations": []}

        res_put = client.put(
            "/api/conversations/conv-abc123",
            json={"name": "Ajustes BK3", "workspace": str(tmp_path)},
        )
        assert res_put.status_code == 200
        assert res_put.json()["name"] == "Ajustes BK3"

        # Simulate fresh store / server restart reading from disk
        app.state.conversation_store = ConversationStore(conv_file)
        res_list = client.get("/api/conversations")
        assert res_list.status_code == 200
        items = res_list.json()["conversations"]
        assert len(items) == 1
        assert items[0]["id"] == "conv-abc123"
        assert items[0]["name"] == "Ajustes BK3"
