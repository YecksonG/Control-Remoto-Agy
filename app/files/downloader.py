from __future__ import annotations

import asyncio
import contextlib
import mimetypes
import os
import tempfile
import zipfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi.responses import StreamingResponse

from app.files.vault_browser import (
    DEFAULT_VAULT_DIR,
    has_hidden_part,
    is_sensitive_text,
)
from app.security import resolve_safe_path

DEFAULT_FILES_ROOT = Path("/home/yg")
CHUNK_SIZE = 64 * 1024
ZIP_SPOOL_MAX_BYTES = 10 * 1024 * 1024

DENYLISTED_DIR_NAMES: frozenset[str] = frozenset({".ssh", ".gnupg"})


def _is_env_filename(name: str) -> bool:
    lower = name.lower()
    return lower == ".env" or lower.endswith(".env") or lower.startswith(".env.")


def _is_pin_hash_name(name: str) -> bool:
    lower = name.lower()
    return lower == "pin_hash" or lower.startswith("pin_hash.")


def _is_antigravity_config(rel_parts: tuple[str, ...]) -> bool:
    for idx in range(len(rel_parts) - 2):
        if (
            rel_parts[idx] == ".config"
            and rel_parts[idx + 1] == "antigravity"
            and rel_parts[idx + 2] == "config.json"
        ):
            return True
    return False


def _has_denylisted_parts(parts: tuple[str, ...]) -> bool:
    for part in parts:
        if part in DENYLISTED_DIR_NAMES:
            return True
        if _is_env_filename(part) or _is_pin_hash_name(part):
            return True
    return _is_antigravity_config(parts)


def is_denylisted(
    resolved_path: Path,
    files_root: Path,
    vault_dir: Path | None = None,
) -> bool:
    """Return True if `resolved_path` is blocked by the security denylist."""
    root_resolved = files_root.resolve()
    try:
        rel_root = resolved_path.relative_to(root_resolved)
    except ValueError:
        return True

    if _has_denylisted_parts(rel_root.parts):
        return True

    if vault_dir is not None:
        vault_resolved = vault_dir.expanduser().resolve()
        if (
            os.path.commonpath([str(vault_resolved), str(resolved_path)])
            == str(vault_resolved)
        ):
            rel_vault = resolved_path.relative_to(vault_resolved)
            if has_hidden_part(rel_vault) or is_sensitive_text(rel_vault.as_posix()):
                return True

    return False


def _content_disposition(filename: str) -> str:
    safe_ascii = (
        filename.replace('"', "")
        .replace("\r", "")
        .replace("\n", "")
        .encode("ascii", "ignore")
        .decode("ascii")
        or "download"
    )
    quoted = quote(filename, safe="")
    return f"attachment; filename=\"{safe_ascii}\"; filename*=UTF-8''{quoted}"


class FileDownloader:
    """Secure directory browser and streaming file/ZIP downloader."""

    def __init__(
        self,
        files_root: Path | None = None,
        vault_dir: Path | None = None,
    ) -> None:
        self.files_root = (files_root or DEFAULT_FILES_ROOT).expanduser()
        self.vault_dir = (vault_dir or DEFAULT_VAULT_DIR).expanduser()

    def _list_sync(self, path: str) -> dict[str, Any]:
        root_resolved = self.files_root.resolve()
        resolved = resolve_safe_path(root_resolved, path or "")
        if _has_denylisted_parts(Path(path).parts) or is_denylisted(
            resolved, root_resolved, self.vault_dir
        ):
            raise PermissionError("Ruta bloqueada por política de seguridad")
        if not resolved.exists():
            raise FileNotFoundError(f"Ruta no encontrada: {path}")
        if not resolved.is_dir():
            raise NotADirectoryError(f"La ruta no es un directorio: {path}")

        entries: list[dict[str, Any]] = []
        for entry in resolved.iterdir():
            try:
                entry_resolved = entry.resolve()
            except OSError:
                continue
            if (
                os.path.commonpath([str(root_resolved), str(entry_resolved)])
                != str(root_resolved)
            ):
                continue
            if is_denylisted(entry, root_resolved, self.vault_dir) or is_denylisted(
                entry_resolved, root_resolved, self.vault_dir
            ):
                continue

            try:
                stat = entry.stat()
                is_dir = entry.is_dir()
            except OSError:
                continue

            rel_entry = entry_resolved.relative_to(root_resolved).as_posix()
            entries.append(
                {
                    "name": entry.name,
                    "path": rel_entry,
                    "is_dir": is_dir,
                    "size": None if is_dir else stat.st_size,
                    "mtime": stat.st_mtime,
                }
            )

        entries.sort(key=lambda item: (not item["is_dir"], item["name"].lower()))
        rel_dir = resolved.relative_to(root_resolved).as_posix()
        return {
            "path": "" if rel_dir == "." else rel_dir,
            "entries": entries,
        }

    async def list_files(self, path: str = "") -> dict[str, Any]:
        """List non-denylisted entries under `files_root`."""
        return await asyncio.to_thread(self._list_sync, path)

    def _build_zip_sync(
        self, target_dir: Path
    ) -> tuple[tempfile.SpooledTemporaryFile[bytes], int]:
        root_resolved = self.files_root.resolve()
        with contextlib.ExitStack() as stack:
            tmp = stack.enter_context(
                tempfile.SpooledTemporaryFile(max_size=ZIP_SPOOL_MAX_BYTES, mode="w+b")
            )
            with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for root, dirs, files in os.walk(target_dir, followlinks=False):
                    root_path = Path(root)
                    kept_dirs: list[str] = []
                    for d in sorted(dirs):
                        cand_dir = root_path / d
                        try:
                            cand_resolved = cand_dir.resolve()
                        except OSError:
                            continue
                        if (
                            os.path.commonpath([str(root_resolved), str(cand_resolved)])
                            != str(root_resolved)
                        ):
                            continue
                        if is_denylisted(
                            cand_dir, root_resolved, self.vault_dir
                        ) or is_denylisted(
                            cand_resolved, root_resolved, self.vault_dir
                        ):
                            continue
                        kept_dirs.append(d)
                    dirs[:] = kept_dirs

                    for fname in sorted(files):
                        file_path = root_path / fname
                        try:
                            file_resolved = file_path.resolve()
                        except OSError:
                            continue
                        if (
                            os.path.commonpath([str(root_resolved), str(file_resolved)])
                            != str(root_resolved)
                        ):
                            continue
                        if is_denylisted(
                            file_path, root_resolved, self.vault_dir
                        ) or is_denylisted(
                            file_resolved, root_resolved, self.vault_dir
                        ):
                            continue
                        if not file_path.is_file():
                            continue
                        arcname = file_path.relative_to(target_dir).as_posix()
                        zf.write(file_path, arcname=arcname)

            tmp.seek(0, os.SEEK_END)
            size = tmp.tell()
            tmp.seek(0)
            stack.pop_all()
            return tmp, size

    def _resolve_download_target(self, path: str) -> Path:
        if not path or not path.strip():
            raise ValueError("La ruta de descarga es obligatoria")
        root_resolved = self.files_root.resolve()
        resolved = resolve_safe_path(root_resolved, path)
        if resolved == root_resolved:
            raise ValueError("No se permite descargar el directorio raíz completo")
        if _has_denylisted_parts(Path(path).parts) or is_denylisted(
            resolved, root_resolved, self.vault_dir
        ):
            raise PermissionError("Acceso denegado a ruta sensible")
        if not resolved.exists():
            raise FileNotFoundError(f"Archivo o carpeta no encontrado: {path}")
        return resolved

    async def build_download_response(self, path: str) -> StreamingResponse:
        """Return a `StreamingResponse` for a single file or a `.zip` directory archive."""
        resolved = await asyncio.to_thread(self._resolve_download_target, path)

        if resolved.is_dir():
            tmp, size = await asyncio.to_thread(self._build_zip_sync, resolved)
            archive_name = f"{resolved.name or 'archive'}.zip"

            async def _zip_stream() -> AsyncIterator[bytes]:
                try:
                    while True:
                        chunk = await asyncio.to_thread(tmp.read, CHUNK_SIZE)
                        if not chunk:
                            break
                        yield chunk
                finally:
                    tmp.close()

            return StreamingResponse(
                _zip_stream(),
                media_type="application/zip",
                headers={
                    "Content-Disposition": _content_disposition(archive_name),
                    "Content-Length": str(size),
                },
            )

        if not resolved.is_file():
            raise FileNotFoundError(f"Archivo no encontrado: {path}")

        size = (await asyncio.to_thread(resolved.stat)).st_size
        media_type, _ = mimetypes.guess_type(resolved.name)

        async def _file_stream() -> AsyncIterator[bytes]:
            fh = await asyncio.to_thread(resolved.open, "rb")
            try:
                while True:
                    chunk = await asyncio.to_thread(fh.read, CHUNK_SIZE)
                    if not chunk:
                        break
                    yield chunk
            finally:
                await asyncio.to_thread(fh.close)

        return StreamingResponse(
            _file_stream(),
            media_type=media_type or "application/octet-stream",
            headers={
                "Content-Disposition": _content_disposition(resolved.name),
                "Content-Length": str(size),
            },
        )
