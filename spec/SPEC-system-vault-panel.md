# Spec: System Controls, Vault Explorer & Backup Terminal — V2

Module ID: `system-vault-panel`
Status: `approved`
Depends on: `core-auth-tailscale`

## Objective
Proveer desde la Web UI control seguro del sistema Dell Latitude 5590 (CPU, RAM, temperatura, cuotas de `omarchy agent usage`, encendido/apagado bajo demanda de `ollama`, `postgresql` y `google-drive-5tb`), exploración/descarga segura de `~/ObsidianVault` y archivos en `/home/yg` (sin el límite de 50 MB de Telegram), y una terminal web de respaldo (`xterm.js` + PTY) que reemplace a `antigravity-mobile` (`ttyd`).

## Tech Stack
- **Telemetría:** Lectura async directa de `/proc/meminfo`, `/proc/loadavg`, `/sys/class/thermal/thermal_zone*/temp` y caches JSON en `~/.cache/omarchy/agent-usage/`.
- **Servicios:** `asyncio.create_subprocess_exec` con `sudo -n systemctl start|stop ollama.service|postgresql.service` (vía regla `/etc/sudoers.d/mewtwo-services`) y `systemctl --user start|stop google-drive-5tb.service`.
- **Vault:** Reutilización de filtros `SENSITIVE_KEYWORDS` de `~/.local/bin/vault-mcp-server.py`.
- **Terminal PTY:** `pty` + `termios` + `fcntl` en Python sobre WebSocket `/ws/terminal` conectado opcionalmente a `tmux`.

## Commands
```bash
.venv/bin/pytest tests/test_system_vault.py -v
```

## Project Structure
```text
Control-Remoto-Agy/
├── app/
│   ├── system/
│   │   ├── telemetry.py     # CPU, RAM, temp, cuotas omarchy agent usage
│   │   ├── services.py      # Allowlist estricta de servicios start/stop/status
│   │   └── pty_terminal.py  # WebSocket PTY bridge con resize (TIOCSWINSZ)
│   └── files/
│       ├── vault_browser.py # Listado/búsqueda en ~/ObsidianVault filtrando sensibles
│       └── downloader.py    # Streaming de archivos grandes y ZIP en StreamingResponse/tempfile
└── tests/
    └── test_system_vault.py
```

## Code Style
- Allowlist cerrada (`ALLOWED_SYSTEM_SERVICES = {"ollama.service", "postgresql.service"}`, `ALLOWED_USER_SERVICES = {"google-drive-5tb.service"}`); prohibido aceptar nombres arbitrarios de unidades.
- Prohibido `subprocess.getoutput` síncrono en endpoints `async`; usar siempre `asyncio.create_subprocess_exec` sin `shell=True`.
- Descargas de carpetas usan `tempfile.TemporaryFile` / streaming por chunks y validan que la ruta no pertenezca a rutas bloqueadas (`.ssh`, `.gnupg`, `.env*`, `~/.config/antigravity/mewtwo.env`, notas con `SENSITIVE_KEYWORDS`).

## Testing Strategy
- **Unit + API tests (`TestClient`):**
  - Rechazo HTTP 403/400 para servicios fuera de la allowlist.
  - Rechazo HTTP 403 al intentar listar/descargar `.ssh`, `.env` o notas sensibles del Vault.
  - Descarga correcta de archivo individual y de carpeta comprimida en `.zip` (corrigiendo el `NameError` de `server.py` anterior).
  - Telemetría devuelve valores válidos sin llamadas síncronas bloqueantes.
  - PTY WebSocket soporta input, output y evento `resize` sin procesos zombis al cerrar.

## Boundaries
- **Always:** Validar rutas con `resolve_safe_path` + denylist de archivos sensibles; limpiar descriptor PTY y PID hijo al cerrar `/ws/terminal`.
- **Ask first:** Crear `/etc/sudoers.d/mewtwo-services` con `NOPASSWD` acotado únicamente a `systemctl start/stop/restart ollama.service postgresql.service` para el usuario `yg`; deshabilitar `antigravity-mobile` si se reemplaza `ttyd`.
- **Never:** Ejecutar comandos arbitrarios de shell en endpoints REST; exponer notas con `SENSITIVE_KEYWORDS` o llaves privadas por la API de archivos.

## Success Criteria
1. Desde el móvil se encienden/apagan `ollama`, `postgresql` y `google-drive-5tb` y se ve el estado real en < 1s.
2. Se muestran CPU load, RAM usada/libre, temperatura `x86_pkg_temp` y cuotas de `omarchy agent usage`.
3. Se pueden buscar y descargar documentos del Vault o `/home/yg` (incluyendo carpetas ZIP y archivos > 50 MB), bloqueando secretos.
4. La pestaña terminal abre una shell interactiva funcional en móvil con ajuste de tamaño (`resize`).

## Out of Scope (Deferred)
- Edición inline de archivos desde la Web UI (solo lectura/descarga; ediciones las hace `agy` o la terminal).
- Suspender/apagar el equipo de forma remota (se añade solo si el usuario lo pide después).

## Open Questions
- Resuelto: `~/.local/bin/antigravity-mobile` (`ttyd` puerto `7681`) se retira/deshabilita una vez validada la pestaña `xterm.js` en la Web UI.
