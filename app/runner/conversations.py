from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

DEFAULT_CONVERSATIONS_FILE = Path("~/.config/antigravity/mewtwo_conversations.json")


class ConversationEntry(BaseModel):
    """Persisted metadata for a mobile chat conversation."""

    id: str
    name: str
    workspace: str = "."
    updated_at: float = Field(default_factory=time.time)


class ConversationStore:
    """Thread/async-friendly JSON file store for mobile conversation history."""

    def __init__(self, store_path: Path | None = None) -> None:
        raw_path = store_path or Path(
            os.getenv("MEWTWO_CONVERSATIONS_FILE") or str(DEFAULT_CONVERSATIONS_FILE)
        )
        self.store_path = raw_path.expanduser()

    def _read_all(self) -> list[dict[str, Any]]:
        if not self.store_path.is_file():
            return []
        try:
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        return data if isinstance(data, list) else []

    def _write_all(self, items: list[dict[str, Any]]) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.store_path.with_suffix(".tmp")
        tmp_path.write_text(
            json.dumps(items[:100], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp_path.replace(self.store_path)

    def list_conversations(self) -> list[ConversationEntry]:
        entries: list[ConversationEntry] = []
        for raw in self._read_all():
            if not isinstance(raw, dict) or not raw.get("id"):
                continue
            entries.append(ConversationEntry.model_validate(raw))
        entries.sort(key=lambda item: item.updated_at, reverse=True)
        return entries

    def upsert(
        self,
        conversation_id: str,
        *,
        name: str | None = None,
        workspace: str | None = None,
    ) -> ConversationEntry:
        clean_id = conversation_id.strip()
        if not clean_id or any(bad in clean_id for bad in ("/", "\\", "..", "\x00")):
            raise ValueError("conversation_id inválido")

        items = self._read_all()
        now = time.time()
        existing_idx = next(
            (i for i, item in enumerate(items) if isinstance(item, dict) and item.get("id") == clean_id),
            None,
        )

        if existing_idx is not None:
            current = dict(items[existing_idx])
            if name and name.strip():
                current["name"] = name.strip()
            if workspace:
                current["workspace"] = workspace
            current["updated_at"] = now
            items[existing_idx] = current
            entry = ConversationEntry.model_validate(current)
        else:
            proj_name = Path(workspace).name if workspace and workspace != "." else "Mewtwo"
            default_name = f"{proj_name} · {clean_id[:6]}"
            entry = ConversationEntry(
                id=clean_id,
                name=(name.strip() if name and name.strip() else default_name),
                workspace=workspace or ".",
                updated_at=now,
            )
            items.insert(0, entry.model_dump())

        self._write_all(items)
        return entry
