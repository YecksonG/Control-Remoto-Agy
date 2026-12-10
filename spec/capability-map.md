# Capability Map: Control-Remoto-Agy (Mewtwo Web UI — V2)

Estado: `approved-specs`
Repositorio canónico: `/home/yg/Documents/Desarrollo/Control-Remoto-Agy`

## Módulos y Dependencias

| Module ID | Responsabilidad | Depende de | Spec |
| :--- | :--- | :--- | :--- |
| `core-auth-tailscale` | Instalación y `tailscale serve` HTTPS, runtime Python `3.14.5` fijado (`.venv`), secretos en `~/.config/antigravity/mewtwo.env` (`0600`), autenticación sin token en query string, saneo de `notify-telegram`, path-safety y retiro de servicios legados | — | [SPEC-core-auth-tailscale.md](./SPEC-core-auth-tailscale.md) |
| `agy-stream-runner` | Ejecución desacoplada de `agy --output-format stream-json` (`StreamReader >= 10MB`), *replay buffer* por `job_id` en disco/memoria, reconexión WebSocket móvil sin matar jobs, selector de modelo/effort y aviso push al finalizar | `core-auth-tailscale` | [SPEC-agy-stream-runner.md](./SPEC-agy-stream-runner.md) |
| `system-vault-panel` | Telemetría CPU/RAM/temperatura, botones on-demand (`ollama`, `postgresql` vía sudoers acotado; `google-drive-5tb` user unit), cuotas `omarchy agent usage`, búsqueda/lectura filtrada de `~/ObsidianVault`, descarga segura de archivos/ZIPs y terminal respaldo `xterm.js` + PTY | `core-auth-tailscale` | [SPEC-system-vault-panel.md](./SPEC-system-vault-panel.md) |
| `invoice-ocr-bridge` | Subida de foto de factura desde móvil, extracción OCR **sin mutar Supabase**, vista previa editable en UI y registro atómico (Compra de Insumos o Gasto General) en `la-parada-del-sabor` únicamente tras confirmación explícita 1-tap | `core-auth-tailscale` | [SPEC-invoice-ocr-bridge.md](./SPEC-invoice-ocr-bridge.md) |
| `mobile-web-ui` | SPA móvil unificada (PWA sobre HTTPS Tailscale, chat streaming con reconexión, visor Vault/descargas, panel de sistema, modal OCR editable y pestaña terminal `xterm.js`), sanitizada contra XSS | `agy-stream-runner`, `system-vault-panel`, `invoice-ocr-bridge` | [SPEC-mobile-web-ui.md](./SPEC-mobile-web-ui.md) |

## Orden de Construcción

`core-auth-tailscale` → (`agy-stream-runner` ∥ `system-vault-panel` ∥ `invoice-ocr-bridge`) → `mobile-web-ui`
