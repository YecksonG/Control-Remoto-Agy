from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, status
from fastapi.responses import StreamingResponse

from app.auth import require_auth, require_ws_auth
from app.files.downloader import FileDownloader
from app.files.vault_browser import VaultBrowser
from app.system.pty_terminal import run_pty_websocket
from app.system.services import ServiceCommandError, ServiceManager
from app.system.telemetry import TelemetryPaths, collect_telemetry

router = APIRouter()


def get_telemetry_paths(request: Request) -> TelemetryPaths:
    """Resolve `TelemetryPaths` from `app.state` or return defaults."""
    paths = getattr(request.app.state, "telemetry_paths", None)
    if isinstance(paths, TelemetryPaths):
        return paths
    return TelemetryPaths()


def get_service_manager(request: Request) -> ServiceManager:
    """Resolve `ServiceManager` from `app.state` or create a default instance."""
    manager = getattr(request.app.state, "service_manager", None)
    if isinstance(manager, ServiceManager):
        return manager
    manager = ServiceManager()
    request.app.state.service_manager = manager
    return manager


def get_vault_browser(request: Request) -> VaultBrowser:
    """Resolve `VaultBrowser` from `app.state` or create a default instance."""
    browser = getattr(request.app.state, "vault_browser", None)
    if isinstance(browser, VaultBrowser):
        return browser
    browser = VaultBrowser()
    request.app.state.vault_browser = browser
    return browser


def get_file_downloader(request: Request) -> FileDownloader:
    """Resolve `FileDownloader` from `app.state` or create a default instance."""
    downloader = getattr(request.app.state, "file_downloader", None)
    if isinstance(downloader, FileDownloader):
        return downloader
    downloader = FileDownloader()
    request.app.state.file_downloader = downloader
    return downloader


@router.get("/api/system/telemetry")
async def get_system_telemetry(
    _user: Annotated[str, Depends(require_auth)],
    telemetry_paths: Annotated[TelemetryPaths, Depends(get_telemetry_paths)],
) -> dict[str, Any]:
    """Return CPU load, memory usage, thermal sensor, and omarchy agent usage."""
    return await collect_telemetry(telemetry_paths)


@router.get("/api/system/services")
async def list_system_services(
    _user: Annotated[str, Depends(require_auth)],
    service_manager: Annotated[ServiceManager, Depends(get_service_manager)],
) -> dict[str, list[dict[str, Any]]]:
    """Return live status of allowlisted systemd services."""
    try:
        services = await service_manager.list_services()
    except ServiceCommandError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    return {"services": services}


@router.post("/api/system/services/{unit}/{action}")
async def control_system_service(
    unit: str,
    action: str,
    _user: Annotated[str, Depends(require_auth)],
    service_manager: Annotated[ServiceManager, Depends(get_service_manager)],
) -> dict[str, Any]:
    """Start, stop, or restart an allowlisted systemd service."""
    try:
        return await service_manager.control_service(unit, action)
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except ServiceCommandError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc


@router.get("/api/vault/search")
async def search_vault(
    _user: Annotated[str, Depends(require_auth)],
    vault_browser: Annotated[VaultBrowser, Depends(get_vault_browser)],
    q: str = Query(default=""),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    """Search non-sensitive Markdown notes in ObsidianVault."""
    results = await vault_browser.search(q, limit=limit)
    return {"query": q, "results": results}


@router.get("/api/vault/read")
async def read_vault_note(
    _user: Annotated[str, Depends(require_auth)],
    vault_browser: Annotated[VaultBrowser, Depends(get_vault_browser)],
    path: str = Query(...),
) -> dict[str, Any]:
    """Read a single non-sensitive Markdown note from ObsidianVault."""
    try:
        return await vault_browser.read_note(path)
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc


@router.get("/api/files/list")
async def list_files(
    _user: Annotated[str, Depends(require_auth)],
    file_downloader: Annotated[FileDownloader, Depends(get_file_downloader)],
    path: str = Query(default=""),
) -> dict[str, Any]:
    """List directory contents under the allowed root, excluding denylisted paths."""
    try:
        return await file_downloader.list_files(path)
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except NotADirectoryError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.get("/api/files/download")
async def download_file_or_dir(
    _user: Annotated[str, Depends(require_auth)],
    file_downloader: Annotated[FileDownloader, Depends(get_file_downloader)],
    path: str = Query(...),
) -> StreamingResponse:
    """Stream a single file or a `.zip` archive of a directory."""
    try:
        return await file_downloader.build_download_response(path)
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc


@router.websocket("/ws/terminal")
async def ws_terminal(
    websocket: WebSocket,
    _user: Annotated[str, Depends(require_ws_auth)],
) -> None:
    """Interactive PTY WebSocket terminal protected by session cookie."""
    await run_pty_websocket(websocket)
