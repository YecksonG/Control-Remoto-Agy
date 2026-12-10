# Task Checklist: Control-Remoto-Agy (Mewtwo Web UI — V2)

## Task 1: Runtime Python 3.14.5 fijado, estructura base y path-safety
**Description:** Crear `.venv` fijado a Python `3.14.5`, reorganizar `Control-Remoto-Agy` bajo `app/`, definir `config/mewtwo.env.example` y `app/security.py` con `resolve_safe_path()` basado en `os.path.commonpath()`.
**Acceptance criteria:**
- [x] `.venv` usa `/home/yg/.local/share/mise/installs/python/3.14.5/bin/python3` con `fastapi`, `uvicorn`, `websockets`, `httpx`, `python-multipart`, `pytest`, `ruff` fijados en `requirements.txt`.
- [x] `resolve_safe_path()` rechaza `../`, symlinks salientes y prefijos hermanos (`uploads_evil`).
- [x] `GET /api/health` responde `200 OK` en `127.0.0.1:7682`.
**Verification:**
- [x] Tests pass: `.venv/bin/pytest tests/test_core_auth.py -k path -v`
- [x] Lint: `.venv/bin/ruff check app/ tests/`
**Dependencies:** None
**Files likely touched:** `requirements.txt`, `app/__init__.py`, `app/config.py`, `app/security.py`, `app/main.py`, `config/mewtwo.env.example`, `tests/test_core_auth.py`
**Estimated scope:** Medium (3-5 files)

## Task 2: Autenticación PIN + Cookie HttpOnly y saneo de `notify-telegram`
**Description:** Implementar login por PIN (`pin_hash` + `pin_salt` en `mewtwo.env`), emisión de cookie `HttpOnly; Secure; SameSite=Strict` + rate-limit (8 intentos -> bloqueo 900s + alerta) y mover credenciales de `~/.local/bin/notify-telegram` a variables de entorno/`mewtwo.env`.
**Acceptance criteria:**
- [x] `POST /api/auth/login` emite cookie segura; rutas `/api/*` y `/ws/*` rechazan requests sin cookie válida (sin aceptar `?token=` en URL).
- [x] `~/.local/bin/notify-telegram` no tiene ningún token literal en código y envía mensajes/archivos leyendo `mewtwo.env`.
**Verification:**
- [x] Tests pass: `.venv/bin/pytest tests/test_core_auth.py -v`
- [x] Manual check: `notify-telegram "Test Mewtwo V2"` entrega mensaje en Telegram.
**Dependencies:** Task 1
**Files likely touched:** `app/auth.py`, `app/main.py`, `tests/test_core_auth.py`, `/home/yg/.local/bin/notify-telegram`
**Estimated scope:** Medium (3-5 files)

## Task 3: Tailscale HTTPS (`tailscale serve`) y unidad `systemd`
**Description:** Instalar y habilitar `tailscale` (`tailscale serve --bg 7682`), apuntar `antigravity-web-copilot.service` al `.venv` de `Control-Remoto-Agy` cargando `EnvironmentFile=%h/.config/antigravity/mewtwo.env`, y deshabilitar `antigravity-cloudflared.service` y `antigravity-telegram.service`.
**Acceptance criteria:**
- [x] `systemctl --user is-active antigravity-web-copilot.service` es `active` sin reinicios.
- [x] `https://<host>.<tailnet>.ts.net/api/health` responde HTTPS válido.
**Verification:**
- [x] Manual check: `systemctl --user status antigravity-web-copilot.service` y `tailscale serve status`.
**Dependencies:** Task 2
**Files likely touched:** `systemd/antigravity-web-copilot.service`, `/home/yg/.config/systemd/user/antigravity-web-copilot.service`
**Estimated scope:** Small (1-2 files)

## Checkpoint: After Tasks 1-3
- [x] `pytest tests/test_core_auth.py` y `ruff check` en verde.
- [x] Acceso HTTPS por Tailscale verificado con el usuario antes de seguir.

## Task 4: Motor `AgyProcess` (`stream-json`) y `JobManager` con replay buffer
**Description:** Implementar el lanzador de `agy --output-format stream-json` con `limit=16*1024*1024`, parser de eventos (`init`, `step_update`, `result`), detección de lock Ghostty (`~/.gemini/antigravity-cli/presence/`), validación `--model` + `--effort`, buffer persistente en `~/.local/state/mewtwo/jobs/` y notificación automática vía `notify-telegram` si no hay cliente conectado al terminar.
**Acceptance criteria:**
- [x] Maneja líneas JSON > 256 KB sin `LimitOverrunError`.
- [x] Almacena eventos numerados (`seq` monotónico) y persiste estado del job independientemente de cualquier WebSocket.
**Verification:**
- [x] Tests pass: `.venv/bin/pytest tests/test_stream_runner.py -k manager -v`
**Dependencies:** Task 2
**Files likely touched:** `app/runner/__init__.py`, `app/runner/models.py`, `app/runner/agy_process.py`, `app/runner/job_manager.py`, `tests/test_stream_runner.py`
**Estimated scope:** Medium (3-5 files)

## Task 5: Endpoints de Jobs y WebSocket `/ws/jobs/{job_id}` con reconexión
**Description:** Exponer `POST /api/jobs`, `GET /api/jobs/{job_id}`, `POST /api/jobs/{job_id}/cancel`, `GET /api/projects` y `/ws/jobs/{job_id}?last_seq=N` sin matar el subproceso cuando el cliente cierra el socket.
**Acceptance criteria:**
- [x] Desconectar y reconectar WebSocket con `last_seq` entrega exactamente los eventos faltantes sin duplicados ni cortes a los 22.5s.
- [x] `cancel` termina el grupo de procesos limpiamente y emite estado `cancelled`.
**Verification:**
- [x] Tests pass: `.venv/bin/pytest tests/test_stream_runner.py -v`
**Dependencies:** Task 4
**Files likely touched:** `app/runner/router.py`, `app/main.py`, `tests/test_stream_runner.py`
**Estimated scope:** Small (2-3 files)

## Task 6: Telemetría, botones on-demand y explorador/descargas del Vault
**Description:** Implementar lectura async de CPU/RAM/temperatura/`omarchy agent usage`, control on-demand de `ollama.service`/`postgresql.service` (vía `/etc/sudoers.d/mewtwo-services`) y `google-drive-5tb.service`, más búsqueda/lectura de `~/ObsidianVault` filtrando `SENSITIVE_KEYWORDS` y descarga streaming (archivo y carpeta `.zip`).
**Acceptance criteria:**
- [x] Endpoints bloquean servicios fuera de allowlist y rutas sensibles (`.ssh`, `.env*`, notas sensibles).
- [x] Descarga de carpetas en ZIP funciona sin errores de memoria o imports faltantes.
**Verification:**
- [x] Tests pass: `.venv/bin/pytest tests/test_system_vault.py -k "not pty" -v`
**Dependencies:** Task 2
**Files likely touched:** `app/system/telemetry.py`, `app/system/services.py`, `app/files/vault_browser.py`, `app/files/downloader.py`, `tests/test_system_vault.py`
**Estimated scope:** Medium (4-5 files)

## Task 7: Terminal respaldo WebSocket PTY (`/ws/terminal`) y retiro de `ttyd`
**Description:** Implementar puente PTY (`pty`/`termios`/`TIOCSWINSZ`) sobre WebSocket `/ws/terminal` en `app/system/pty_terminal.py` con limpieza estricta de PID al desconectar, y retirar `~/.local/bin/antigravity-mobile` una vez verificado.
**Acceptance criteria:**
- [x] `/ws/terminal` soporta I/O interactivo y eventos `resize`, sin dejar procesos hijos huérfanos tras cierre.
**Verification:**
- [x] Tests pass: `.venv/bin/pytest tests/test_system_vault.py -v`
**Dependencies:** Task 6
**Files likely touched:** `app/system/pty_terminal.py`, `app/system/router.py`, `app/main.py`, `tests/test_system_vault.py`
**Estimated scope:** Small (3-4 files)

## Task 8: Endpoints internos OCR/Confirm en `la-parada-del-sabor` (Opción A)
**Description:** Añadir en `la-parada-del-sabor` las rutas `/api/remote/gastos/ocr-preview` (solo lectura, reutilizando `reconciliarDesfaseFacturaFiscal` sin insertar proveedores/insumos) y `/api/remote/gastos/confirm` (llamando `registrarCompraMultiInsumo` o `crearGasto` + subida a `comprobantes-gastos`), protegidas por `REMOTE_API_SECRET` y `SUPABASE_SERVICE_ROLE_KEY`.
**Acceptance criteria:**
- [x] `/api/remote/gastos/ocr-preview` devuelve borrador estructurado con 0 escrituras en Supabase.
- [x] `/api/remote/gastos/confirm` soporta tanto Compra de Insumos como Gasto General y valida `REMOTE_API_SECRET`.
**Verification:**
- [x] Build & typecheck en `la-parada-del-sabor`: `npm run typecheck` / `npm run build` (o `tsc --noEmit`).
**Dependencies:** None (requiere `SUPABASE_SERVICE_ROLE_KEY` configurado por el usuario en `.env.local` y Vercel)
**Files likely touched:** `/home/yg/Documents/Desarrollo/la-parada-del-sabor/src/app/api/remote/gastos/ocr-preview/route.ts`, `/home/yg/Documents/Desarrollo/la-parada-del-sabor/src/app/api/remote/gastos/confirm/route.ts`, `/home/yg/Documents/Desarrollo/la-parada-del-sabor/src/lib/supabase/admin.ts`
**Estimated scope:** Medium (3 files)

## Task 9: Puente `app/invoices/` en `Control-Remoto-Agy`
**Description:** Implementar `POST /api/invoices/ocr` y `POST /api/invoices/confirm` en `Control-Remoto-Agy` con almacén de borradores `draft_id` de un solo uso (HTTP 409 si se reenvía) reenviando hacia `SABOR_BASE_URL` en Vercel con `REMOTE_API_SECRET`.
**Acceptance criteria:**
- [x] Reenvío duplicado del mismo `draft_id` devuelve `409 Conflict`.
- [x] Maneja timeouts y errores de red hacia Vercel devolviendo mensajes claros a la UI.
**Verification:**
- [x] Tests pass: `.venv/bin/pytest tests/test_invoice_ocr.py -v`
**Dependencies:** Task 2, Task 8
**Files likely touched:** `app/invoices/__init__.py`, `app/invoices/schemas.py`, `app/invoices/sabor_client.py`, `app/invoices/router.py`, `tests/test_invoice_ocr.py`
**Estimated scope:** Medium (4-5 files)

## Checkpoint: After Tasks 4-9
- [x] Suite completa backend (`pytest tests/ -v`) y `ruff check` en verde.

## Task 10: PWA Shell y Chat Streaming móvil (`mobile-web-ui`)
**Description:** Crear `static/index.html`, `manifest.json`, `service-worker.js`, `css/app.css`, `js/api.js` y `js/chat.js` con diseño móvil-first, selector de proyecto/modelo/effort, toggle de `notify-telegram`, reconexión automática `last_seq` y sanitización estricta (`textContent` + `DOMPurify`).
**Acceptance criteria:**
- [x] 0 XSS posibles en mensajes de usuario, proyectos o errores WS.
- [x] `ws.onclose` restaura el estado de botones y reconecta si hay job activo; 0 errores 404 (incluyendo `service-worker.js`).
**Verification:**
- [x] Tests pass: `.venv/bin/pytest tests/test_ui_smoke.py -v`
**Dependencies:** Task 5
**Files likely touched:** `static/index.html`, `static/manifest.json`, `static/service-worker.js`, `static/css/app.css`, `static/js/api.js`, `static/js/chat.js`
**Estimated scope:** Large (6 files — dividir HTML/CSS/API de `chat.js` si crece)

## Task 11: Vistas Sistema/Vault, Modal OCR editable y Terminal `xterm.js`
**Description:** Implementar `js/system-panel.js`, `js/vault-files.js`, `js/ocr-modal.js` (edición completa para Compra de Insumos y Gasto General + botón confirmar 1-tap) y `js/terminal.js` (`xterm.js` + `FitAddon`).
**Acceptance criteria:**
- [x] Permite editar proveedor, fecha, monto/tasa, categoría o ítems antes de confirmar factura.
- [x] Botones de servicios, búsqueda/descarga Vault y terminal `xterm.js` operativos en viewport `390x844`.
**Verification:**
- [x] Tests pass: `.venv/bin/pytest tests/test_ui_smoke.py -v`
**Dependencies:** Task 7, Task 9, Task 10
**Files likely touched:** `static/js/system-panel.js`, `static/js/vault-files.js`, `static/js/ocr-modal.js`, `static/js/terminal.js`, `tests/test_ui_smoke.py`
**Estimated scope:** Medium (5 files)

## Task 12: Verificación E2E en navegador móvil, limpieza de legados y cierre
**Description:** Ejecutar verificación en navegador headless (`browser-testing-with-devtools` en `390x844`), confirmar ausencia de errores de consola/XSS, retirar `antigravity-mobile` (`ttyd`) y guardar hito final en `~/ObsidianVault`.
**Acceptance criteria:**
- [x] Verificación completa en navegador (`390x844`) sin errores JS/404.
- [x] `antigravity-cloudflared.service`, `antigravity-telegram.service` y `antigravity-mobile` retirados/deshabilitados.
**Verification:**
- [x] Full suite: `.venv/bin/pytest tests/ -v && .venv/bin/ruff check app/ tests/`
**Dependencies:** Task 11
**Files likely touched:** `tests/test_ui_smoke.py`, Obsidian Vault note
**Estimated scope:** Small (1-2 files)

## Checkpoint: Complete
- [x] Todo aprobado y verificado end-to-end por Tailscale HTTPS desde móvil real.
