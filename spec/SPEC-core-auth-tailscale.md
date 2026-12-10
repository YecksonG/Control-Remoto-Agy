# Spec: Core Auth, Tailscale HTTPS & Runtime Hardening — V2

Module ID: `core-auth-tailscale`
Status: `approved`

## Objective
Consolidar el backend de Mewtwo en `/home/yg/Documents/Desarrollo/Control-Remoto-Agy` sobre Python `3.14.5` fijado (`.venv`), expuesto exclusivamente mediante **Tailscale HTTPS** (`tailscale serve` hacia `127.0.0.1:7682`), eliminando exposición pública (`trycloudflare.com` / `pyngrok`), secretos hardcodeados en código, tokens en query strings y vulnerabilidades de path traversal.

## Tech Stack
- **Python:** `3.14.5` (`/home/yg/.local/share/mise/installs/python/3.14.5/bin/python3`) en `.venv` dedicado.
- **Backend:** FastAPI + Uvicorn (bind estricto en `127.0.0.1:7682`).
- **Red / TLS:** `tailscale` + `tailscaled.service` + `tailscale serve --bg 7682` (`https://<host>.<tailnet>.ts.net`).
- **Notificaciones Push:** `~/.local/bin/notify-telegram` (unidireccional, leyendo token desde env / `~/.config/antigravity/mewtwo.env`).

## Commands
```bash
# Crear entorno fijado
/home/yg/.local/share/mise/installs/python/3.14.5/bin/python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# Desarrollo local
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 7682

# Tests y lint
.venv/bin/pytest tests/test_core_auth.py -v
.venv/bin/ruff check app/ tests/
```

## Project Structure
```text
Control-Remoto-Agy/
├── app/
│   ├── main.py              # FastAPI app + lifecycle + static mount
│   ├── config.py            # Carga de mewtwo.env y rutas seguras
│   ├── auth.py              # Login PIN, HMAC/HttpOnly cookie + rate limit
│   └── security.py          # resolve_safe_path() con os.path.commonpath()
├── config/
│   └── mewtwo.env.example   # Plantilla sin secretos
├── systemd/
│   └── antigravity-web-copilot.service
└── tests/
    └── test_core_auth.py
```

## Code Style
```python
from pathlib import Path
import os

def resolve_safe_path(base_dir: Path, target: str) -> Path:
    base_resolved = base_dir.resolve()
    candidate = (base_resolved / target).resolve()
    if os.path.commonpath([str(base_resolved), str(candidate)]) != str(base_resolved):
        raise PermissionError("Path fuera del directorio permitido")
    return candidate
```
- Validación estricta de rutas con `os.path.commonpath()`, nunca `.startswith()` sobre strings.
- Secretos cargados exclusivamente por variables de entorno / `EnvironmentFile=~/.config/antigravity/mewtwo.env` (`chmod 600`).

## Testing Strategy
- **Framework:** `pytest` + `fastapi.testclient.TestClient`.
- **Cobertura requerida:**
  - `POST /api/auth/login` emite cookie `HttpOnly; Secure; SameSite=Strict` (y rechaza PIN incorrecto + bloquea tras 8 intentos con alerta).
  - Rutas protegidas y handshake WebSocket (`/ws/*`) validan cookie de sesión (nunca `?token=` en URL).
  - `resolve_safe_path` bloquea `../`, symlinks salientes y prefijos hermanos (`uploads_evil`).
  - `notify-telegram` funciona leyendo `TELEGRAM_BOT_TOKEN` y `TELEGRAM_CHAT_ID` desde entorno sin token hardcodeado.

## Boundaries
- **Always:** Bind exclusivo en `127.0.0.1:7682`; usar Python `3.14.5` absoluto en `systemd`; proteger `mewtwo.env` con `0600`.
- **Ask first:** Instalar `tailscale` (`sudo pacman -S tailscale`), habilitar `tailscaled.service` y autenticar el nodo con `sudo tailscale up`.
- **Never:** Subir `mewtwo.env`, `pin_hash` o `TELEGRAM_BOT_TOKEN` a Git; exponer el puerto `7682` en `0.0.0.0`; aceptar `?token=` en WebSocket URL.

## Success Criteria
1. `https://<host>.<tailnet>.ts.net` sirve la app vía `tailscale serve` con certificado HTTPS válido y sin puertos públicos abiertos.
2. `antigravity-web-copilot.service` corre estable (0 reinicios por mismatch de Python) apuntando a `/home/yg/Documents/Desarrollo/Control-Remoto-Agy/.venv/bin/uvicorn`.
3. Servicios legados (`antigravity-cloudflared.service`, `antigravity-telegram.service`) quedan deshabilitados; `~/.local/bin/notify-telegram` no contiene tokens literales en código.
4. Todos los tests de `tests/test_core_auth.py` pasan en verde.

## Out of Scope (Deferred)
- Autenticación multiusuario o OAuth externo (solo usuario único `yg` dentro de la Tailnet + PIN).
- Despliegue en servidor Linux separado (V3).

## Open Questions
- Ninguna bloqueante (HTTPS por Tailscale y consolidación en `Control-Remoto-Agy` ya confirmados).
