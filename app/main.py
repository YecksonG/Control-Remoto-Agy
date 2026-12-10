from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Request,
    Response,
    WebSocket,
    status,
)
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.auth import (
    LOCKOUT_SECONDS,
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    create_session_token,
    get_client_ip,
    rate_limiter,
    require_auth,
    require_ws_auth,
    send_lockout_alert,
    verify_pin,
)
from app.config import get_settings
from app.invoices.router import router as invoices_router
from app.runner.job_manager import JobManager
from app.runner.router import create_default_job_manager
from app.runner.router import router as runner_router
from app.system.router import router as system_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Initialize shared `JobManager` and shut it down cleanly on exit."""
    if not isinstance(getattr(app.state, "job_manager", None), JobManager):
        app.state.job_manager = create_default_job_manager()
    try:
        yield
    finally:
        manager = getattr(app.state, "job_manager", None)
        if isinstance(manager, JobManager):
            await manager.shutdown()


STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

app = FastAPI(title="Mewtwo Control Remoto V2", lifespan=lifespan)
app.include_router(runner_router)
app.include_router(system_router)
app.include_router(invoices_router)
if STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
async def index_page() -> FileResponse:
    """Serve the mobile-first PWA shell."""
    return FileResponse(STATIC_DIR / "index.html", media_type="text/html")


@app.get("/manifest.json", include_in_schema=False)
async def pwa_manifest() -> FileResponse:
    """Serve the PWA web app manifest."""
    return FileResponse(
        STATIC_DIR / "manifest.json",
        media_type="application/manifest+json",
    )


@app.get("/service-worker.js", include_in_schema=False)
async def pwa_service_worker() -> FileResponse:
    """Serve the PWA service worker with no-cache headers."""
    return FileResponse(
        STATIC_DIR / "service-worker.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


class LoginRequest(BaseModel):
    pin: str


@app.get("/api/health")
async def health() -> dict[str, str]:
    """Liveness check endpoint."""
    return {"status": "ok"}


@app.post("/api/auth/login")
async def login(
    payload: LoginRequest, request: Request, response: Response
) -> dict[str, str]:
    """Authenticate with PIN, enforcing per-IP rate limits and issuing HttpOnly cookie."""
    ip = get_client_ip(request)
    locked, retry_after = rate_limiter.check_locked(ip)
    if locked:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Demasiados intentos fallidos. Intenta más tarde.",
            headers={"Retry-After": str(retry_after)},
        )

    settings = get_settings()
    if not settings.pin_hash or not settings.session_secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Autenticación no configurada",
        )

    if not verify_pin(payload.pin, settings.pin_hash, settings.pin_salt):
        newly_locked, _ = rate_limiter.record_failure(ip)
        if newly_locked:
            send_lockout_alert(ip)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Demasiados intentos fallidos. Intenta más tarde.",
                headers={"Retry-After": str(LOCKOUT_SECONDS)},
            )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="PIN incorrecto",
        )

    rate_limiter.record_success(ip)
    token = create_session_token(settings.session_secret)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=True,
        samesite="strict",
        path="/",
    )
    return {"status": "ok"}


@app.post("/api/auth/logout")
async def logout(response: Response) -> dict[str, str]:
    """Clear the session cookie."""
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        httponly=True,
        secure=True,
        samesite="strict",
        path="/",
    )
    return {"status": "ok"}


@app.get("/api/auth/me")
async def auth_me(user: str = Depends(require_auth)) -> dict[str, str | bool]:
    """Return current authenticated session info."""
    return {"authenticated": True, "user": user}


@app.websocket("/ws/ping")
async def ws_ping(websocket: WebSocket, user: str = Depends(require_ws_auth)) -> None:
    """Protected WebSocket liveness endpoint."""
    await websocket.accept()
    await websocket.send_json({"status": "ok", "user": user})
    await websocket.close()


if __name__ == "__main__":
    import uvicorn

    settings = get_settings()
    uvicorn.run("app.main:app", host=settings.host, port=settings.port)
