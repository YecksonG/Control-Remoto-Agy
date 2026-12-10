from fastapi import FastAPI

from app.config import get_settings

app = FastAPI(title="Mewtwo Control Remoto V2")


@app.get("/api/health")
async def health() -> dict[str, str]:
    """Liveness check endpoint."""
    return {"status": "ok"}


if __name__ == "__main__":
    import uvicorn

    settings = get_settings()
    uvicorn.run("app.main:app", host=settings.host, port=settings.port)
