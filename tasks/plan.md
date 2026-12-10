# Implementation Plan: Control-Remoto-Agy (Mewtwo Web UI — V2)

Source specs:
- [spec/capability-map.md](../spec/capability-map.md)
- [spec/SPEC-core-auth-tailscale.md](../spec/SPEC-core-auth-tailscale.md)
- [spec/SPEC-agy-stream-runner.md](../spec/SPEC-agy-stream-runner.md)
- [spec/SPEC-system-vault-panel.md](../spec/SPEC-system-vault-panel.md)
- [spec/SPEC-invoice-ocr-bridge.md](../spec/SPEC-invoice-ocr-bridge.md)
- [spec/SPEC-mobile-web-ui.md](../spec/SPEC-mobile-web-ui.md)

## Overview
Unificar Mewtwo remoto en `/home/yg/Documents/Desarrollo/Control-Remoto-Agy` como una aplicación FastAPI + SPA PWA móvil-first servida sobre **Tailscale HTTPS** (`tailscale serve` hacia `127.0.0.1:7682`), con ejecución desacoplada de `agy` vía `stream-json` + *replay buffer*, panel de sistema/Vault/descargas + terminal `xterm.js` PTY, puente OCR editable hacia `la-parada-del-sabor` en Vercel (Opción A) y notificaciones push unidireccionales con `notify-telegram`.

## Architecture Decisions
1. **FastAPI + Uvicorn en Python `3.14.5` fijado (`.venv`):** Elimina el crash-loop causado por `mise python/latest` y evita el starvation de PONGs de `aiohttp`.
2. **Tailscale HTTPS (`tailscale serve`) como único plano de red:** Sin túneles públicos `trycloudflare.com` ni `pyngrok`; habilita `Secure` cookies, PWA, portapapeles y dictado web.
3. **Runner desacoplado con `seq` monotónico y buffer en disco:** `proc.stdout` (límite 16 MB) se lee en una `asyncio.Task` separada del WebSocket; si el móvil apaga pantalla, el job continúa y reconecta con `last_seq`.
4. **Opción A para Facturas (`la-parada-del-sabor` en Vercel):** Dos endpoints `/api/remote/gastos/ocr-preview` (solo lectura, sin mutar BD) y `/api/remote/gastos/confirm` protegidos con `REMOTE_API_SECRET` y `SUPABASE_SERVICE_ROLE_KEY`.
5. **Seguridad estricta:** Secretos en `~/.config/antigravity/mewtwo.env` (`0600`), validación de rutas con `os.path.commonpath()`, filtros `SENSITIVE_KEYWORDS` para Vault, sudoers acotado para `ollama`/`postgresql` y cero `.innerHTML` sin `DOMPurify`.

## Risks & Mitigations
- **Bloqueo por sesión Ghostty activa:** Verificar `~/.gemini/antigravity-cli/presence/<conv_id>.lock` antes de lanzar `agy --conversation` y devolver advertencia clara.
- **Límites de envío en `la-parada-del-sabor` (Vercel):** Mantener payloads bajo `6mb` (`next.config.ts`) o subir comprobante optimizado; usar `draft_id` idempotente contra doble tap.
- **Requerimientos manuales de sistema (`sudo`/cuentas):** Instalar `tailscale`, activar regla `/etc/sudoers.d/mewtwo-services` y configurar `SUPABASE_SERVICE_ROLE_KEY` en Vercel requieren confirmación/acción puntual del usuario en el checkpoint correspondiente.

## Task List

### Phase 1: Foundation (`core-auth-tailscale`)
- [ ] Task 1: Crear `.venv` fijado en Python `3.14.5`, estructura `app/`, `config/mewtwo.env.example` y `resolve_safe_path()`
- [ ] Task 2: Implementar Auth (PIN hash+salt, cookie `HttpOnly; Secure; SameSite=Strict`, rate-limit) y sanear `notify-telegram`
- [ ] Task 3: Configurar `tailscale serve` HTTPS + `systemd` `antigravity-web-copilot.service` y deshabilitar legados (`cloudflared`/`telegram-daemon`)

### Checkpoint: Foundation
- [ ] `pytest tests/test_core_auth.py` y `ruff check` en verde; app accesible por Tailscale HTTPS con cookie segura y `notify-telegram` operativo sin tokens en código.

### Phase 2: Core Backend Capabilities (paralelizables tras Phase 1)
- [ ] Task 4 (`agy-stream-runner`): Implementar `AgyProcess` (`stream-json`, límite 16 MB, lock Ghostty, `--model` + `--effort`) y `JobManager` con *replay buffer* y `notify-telegram`
- [ ] Task 5 (`agy-stream-runner`): Exponer endpoints `/api/jobs*` y WebSocket `/ws/jobs/{job_id}` con reconexión `last_seq` y cancelación limpia
- [ ] Task 6 (`system-vault-panel`): Implementar telemetría async (`/proc`, `/sys`, `omarchy agent usage`), control on-demand de servicios (`sudoers` acotado) y Vault/descargas seguras
- [ ] Task 7 (`system-vault-panel`): Implementar terminal respaldo WebSocket PTY (`/ws/terminal`) y retirar `antigravity-mobile` (`ttyd`)
- [ ] Task 8 (`invoice-ocr-bridge` - Vercel): Añadir `/api/remote/gastos/ocr-preview` y `/api/remote/gastos/confirm` en `la-parada-del-sabor` (Compra de Insumos + Gasto General, sin mutar BD en preview)
- [ ] Task 9 (`invoice-ocr-bridge` - Mewtwo): Implementar `app/invoices/` (`POST /api/invoices/ocr`, `POST /api/invoices/confirm` con `draft_id` idempotente)

### Checkpoint: Core Backend Capabilities
- [ ] Todos los tests backend (`test_stream_runner.py`, `test_system_vault.py`, `test_invoice_ocr.py`) pasan en verde sin procesos zombis ni escrituras prematuras en BD.

### Phase 3: Mobile Web UI & Verification (`mobile-web-ui`)
- [ ] Task 10: Construir shell PWA (`index.html`, `manifest.json`, `service-worker.js`) + chat streaming (`chat.js`) con reconexión `last_seq` y render XSS-safe
- [ ] Task 11: Construir vistas de Sistema/Vault (`system-panel.js`, `vault-files.js`), modal OCR editable (`ocr-modal.js`) y pestaña Terminal (`terminal.js` + `xterm.js`)
- [ ] Task 12: Verificación E2E en navegador (`browser-testing-with-devtools` en viewport `390x844`), auditoría de seguridad final y limpieza de legados

### Checkpoint: Complete
- [ ] Flujo completo verificado en móvil vía Tailscale HTTPS y guardado de hito en `~/ObsidianVault`.
