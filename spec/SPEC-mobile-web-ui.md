# Spec: Mobile Web UI (Mewtwo SPA) — V2

Module ID: `mobile-web-ui`
Status: `approved`
Depends on: `agy-stream-runner`, `system-vault-panel`, `invoice-ocr-bridge`

## Objective
Construir una interfaz web móvil-first (PWA instalable vía Tailscale HTTPS) limpia, rápida y segura contra XSS que unifique en 4 vistas el chat en streaming con `agy`, el puente OCR editable de facturas, el explorador del Vault/archivos y el panel de servicios/terminal respaldo.

## Tech Stack
- **Frontend:** HTML/JS/CSS modular servido por FastAPI (`/static/`), Tailwind, `DOMPurify` obligatorio para todo renderizado Markdown/HTML, `marked`, `lucide` y `xterm.js` (para pestaña Terminal).
- **Paleta Visual (Portfolio Yeckson):**
  - `--background: #08090a`, `--foreground: #f7f8f8`
  - `--card: #0c0d12`, `--card-hover: #12141c`
  - `--border: rgba(255, 255, 255, 0.08)`, `--border-hover: rgba(6, 182, 212, 0.4)`
  - `--accent: #06b6d4`, `--accent-glow: #22d3ee`, `--success: #10b981`, `--muted: #94a3b8`
- **PWA:** `manifest.json` + `service-worker.js` mínimo (corrigiendo el 404 actual).

## Commands
```bash
# Verificación de sintaxis JS / Playwright o DevTools headless sobre Tailscale/localhost
.venv/bin/pytest tests/test_ui_smoke.py -v
```

## Project Structure
```text
Control-Remoto-Agy/
├── static/
│   ├── index.html           # Shell PWA móvil-first (safe-area, viewport mobile)
│   ├── manifest.json
│   ├── service-worker.js
│   ├── css/app.css
│   └── js/
│       ├── api.js           # Fetch con cookie de sesión y manejo 401
│       ├── chat.js          # WebSocket con last_seq replay, selector modelo/effort y Stop real
│       ├── ocr-modal.js     # Vista previa editable Compra de Insumos / Gasto General
│       ├── system-panel.js  # Telemetría, botones servicios on-demand y cuotas agent usage
│       ├── vault-files.js   # Búsqueda Vault y descargas
│       └── terminal.js      # xterm.js + WebSocket PTY + FitAddon
└── tests/
    └── test_ui_smoke.py
```

## Code Style
- **Cero XSS:** Todo texto de usuario, nombre de proyecto, error WS o salida de herramienta se inserta vía `.textContent` o `DOMPurify.sanitize(marked.parse(...))`. Prohibido interpolar strings no confiables en `.innerHTML`.
- **Estado de UI determinista:** `ws.onclose` y `ws.onerror` siempre restauran botones (`setGeneratingUI(false)`) e intentan reconexión automática con `last_seq` si el job sigue activo.

## Testing Strategy
- **E2E / Browser verification (`browser-testing-with-devtools`):**
  - Verificar en viewport móvil (`390x844`) sin errores de consola ni recursos 404 (incluyendo `service-worker.js`).
  - Probar login con PIN, envío de prompt con reconexión simulada, renderizado seguro de payload `<img src=x onerror=alert(1)>` como texto inerte, modal OCR editable y resize de `xterm.js`.

## Boundaries
- **Always:** Usar `textContent` / `DOMPurify` en todo render; mantener targets táctiles >= 44px para uso con pulgar en móvil; incluir feedback visible de estado de conexión WebSocket.
- **Ask first:** Agregar frameworks pesados con build step (Vite/React) si no hacen falta frente a JS modular limpio.
- **Never:** Guardar tokens en `localStorage` si se usa cookie `HttpOnly`; dejar botones bloqueados cuando cae el socket.

## Success Criteria
1. Usable cómodamente desde navegador móvil (Chrome/Safari Android/iOS) en `390x844` e instalable como PWA sobre HTTPS Tailscale.
2. 0 errores en consola del navegador y 0 inyecciones XSS posibles en chat, proyectos o errores.
3. Todas las acciones clave (chatear con streaming, adjuntar factura + editar + confirmar, ver/descargar doc del Vault, encender/apagar `ollama`, abrir terminal respaldo) están accesibles en máximo 2 toques.

## Out of Scope (Deferred)
- Modo offline completo con cola de prompts en IndexedDB.
- Soporte multi-tema dinámico conectado al tema de Omarchy (V3).

## Open Questions
- Ninguna bloqueante (se implementará con `frontend-ui-engineering` y verificación en navegador).
