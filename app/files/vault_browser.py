from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

from app.security import resolve_safe_path

DEFAULT_VAULT_DIR = Path("~/ObsidianVault")

SENSITIVE_KEYWORDS: tuple[str, ...] = (
    "credenciales",
    "password",
    "contraseña",
    "firewall",
    "bypass",
    "key",
    "secreto",
    "privado",
    "nordvpn",
    "token",
    "env",
)


def is_sensitive_text(value: str) -> bool:
    """Return True if `value` contains any sensitive keyword (case-insensitive)."""
    lowered = value.lower()
    return any(keyword in lowered for keyword in SENSITIVE_KEYWORDS)


def has_hidden_part(rel_path: Path) -> bool:
    """Return True if any path segment is hidden (starts with `.`)."""
    return any(part.startswith(".") for part in rel_path.parts if part not in ("", "."))


def _extract_snippet(content: str, query_lower: str, max_len: int = 180) -> str:
    if not content:
        return ""
    if query_lower:
        idx = content.lower().find(query_lower)
        if idx >= 0:
            start = max(0, idx - 40)
            end = min(len(content), idx + max_len - 40)
            snippet = content[start:end].replace("\n", " ").strip()
            if start > 0:
                snippet = "…" + snippet
            if end < len(content):
                snippet = snippet + "…"
            return snippet
    for line in content.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("---"):
            return stripped[:max_len]
    return ""


class VaultBrowser:
    """Read-only search and note reader for ObsidianVault with sensitivity filtering."""

    def __init__(self, vault_dir: Path | None = None) -> None:
        self.vault_dir = (vault_dir or DEFAULT_VAULT_DIR).expanduser()

    def _search_sync(self, query: str, limit: int) -> list[dict[str, Any]]:
        if not self.vault_dir.is_dir():
            return []

        q = query.strip()
        if q and is_sensitive_text(q):
            return []

        base_resolved = self.vault_dir.resolve()
        q_lower = q.lower()
        matches: list[tuple[int, float, dict[str, Any]]] = []

        for root, dirs, files in os.walk(base_resolved, followlinks=False):
            root_path = Path(root)
            # Prune hidden and sensitive directories in-place
            dirs[:] = sorted(
                d
                for d in dirs
                if not d.startswith(".") and not is_sensitive_text(d)
            )
            for fname in sorted(files):
                if fname.startswith(".") or not fname.lower().endswith(".md"):
                    continue
                file_path = root_path / fname
                try:
                    resolved_file = file_path.resolve()
                except OSError:
                    continue
                if (
                    os.path.commonpath([str(base_resolved), str(resolved_file)])
                    != str(base_resolved)
                ):
                    continue
                if not resolved_file.is_file():
                    continue

                rel_unresolved = file_path.relative_to(base_resolved)
                rel_resolved = resolved_file.relative_to(base_resolved)
                rel_str = rel_unresolved.as_posix()
                if (
                    has_hidden_part(rel_unresolved)
                    or has_hidden_part(rel_resolved)
                    or is_sensitive_text(rel_str)
                    or is_sensitive_text(rel_resolved.as_posix())
                ):
                    continue

                try:
                    stat = file_path.stat()
                except OSError:
                    continue

                path_hit = bool(q_lower and q_lower in rel_str.lower())
                snippet = ""
                content_hit = False

                if q_lower:
                    try:
                        content = file_path.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        continue
                    if q_lower in content.lower():
                        content_hit = True
                    if not path_hit and not content_hit:
                        continue
                    snippet = _extract_snippet(content, q_lower)
                else:
                    try:
                        head = file_path.read_text(encoding="utf-8", errors="replace")[:512]
                        snippet = _extract_snippet(head, "")
                    except OSError:
                        snippet = ""

                rank = 0 if path_hit else 1
                matches.append(
                    (
                        rank,
                        -stat.st_mtime,
                        {
                            "path": rel_str,
                            "name": file_path.stem,
                            "snippet": snippet,
                            "size": stat.st_size,
                            "mtime": stat.st_mtime,
                        },
                    )
                )

        matches.sort(key=lambda item: (item[0], item[1]))
        return [item[2] for item in matches[:limit]]

    async def search(self, query: str = "", limit: int = 50) -> list[dict[str, Any]]:
        """Search non-sensitive Markdown notes in the vault."""
        safe_limit = max(1, min(limit, 200))
        return await asyncio.to_thread(self._search_sync, query, safe_limit)

    def _read_sync(self, path: str) -> dict[str, Any]:
        if not path or not path.strip():
            raise ValueError("La ruta de la nota es obligatoria")
        if is_sensitive_text(path):
            raise PermissionError("Nota bloqueada por política de seguridad")

        base_resolved = self.vault_dir.resolve()
        resolved = resolve_safe_path(base_resolved, path)
        rel_path = resolved.relative_to(base_resolved)

        if has_hidden_part(rel_path) or is_sensitive_text(rel_path.as_posix()):
            raise PermissionError("Nota bloqueada por política de seguridad")
        if not resolved.exists() or not resolved.is_file():
            raise FileNotFoundError(f"Nota no encontrada: {rel_path.as_posix()}")
        if resolved.suffix.lower() != ".md":
            raise PermissionError("Solo se permite leer notas Markdown (.md)")

        content = resolved.read_text(encoding="utf-8", errors="replace")
        stat = resolved.stat()
        return {
            "path": rel_path.as_posix(),
            "name": resolved.name,
            "content": content,
            "size": stat.st_size,
        }

    async def read_note(self, path: str) -> dict[str, Any]:
        """Read a single non-sensitive Markdown note from the vault."""
        return await asyncio.to_thread(self._read_sync, path)
