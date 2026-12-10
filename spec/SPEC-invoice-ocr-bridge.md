# Spec: Invoice OCR Bridge (La Parada del Sabor) — V2

Module ID: `invoice-ocr-bridge`
Status: `approved`
Depends on: `core-auth-tailscale`

## Objective
Permitir adjuntar desde el móvil la foto de una factura de **La Parada del Sabor**, ejecutar la extracción OCR **en modo solo-lectura (sin crear proveedores, insumos ni gastos en Supabase)**, presentar una vista previa editable en la Web UI para **Compra de Insumos** o **Gasto General**, y registrar la transacción definitiva únicamente cuando el usuario presione **Confirmar**.

## Tech Stack
- **OCR:** Gemini API (`GEMINI_API_KEY`, modelo `gemini-flash-lite-latest` con fallback) aplicando la lógica de reconciliación fiscal venezolana (`reconciliarDesfaseFacturaFiscal`).
- **Destino de datos:** Proyecto `la-parada-del-sabor` (`/home/yg/Documents/Desarrollo/la-parada-del-sabor`), bucket Supabase `comprobantes-gastos` y tablas de compras/gastos.
- **Validación:** Pydantic schemas para `DraftCompraInsumos` y `DraftGastoGeneral`.

## Commands
```bash
.venv/bin/pytest tests/test_invoice_ocr.py -v
```

## Project Structure
```text
Control-Remoto-Agy/
├── app/
│   ├── invoices/
│   │   ├── router.py        # POST /api/invoices/ocr, POST /api/invoices/confirm
│   │   ├── ocr_service.py   # Extracción OCR sin efectos secundarios en BD
│   │   ├── sabor_client.py  # Cliente hacia Supabase / endpoint La Parada del Sabor
│   │   └── schemas.py       # DraftCompraInsumos, DraftGastoGeneral, ConfirmPayload
└── tests/
    └── test_invoice_ocr.py
```

## Code Style
- **Separación estricta Preview vs Commit:** `POST /api/invoices/ocr` **jamás** ejecuta `INSERT` ni `UPDATE` en `proveedores`, `insumos`, `compras` o `gastos`. Solo devuelve JSON con los campos detectados, sugerencias de `proveedor_id`/`insumo_id` existentes y un `draft_id` temporal.
- **Idempotencia:** `POST /api/invoices/confirm` exige un `draft_id` válido de un solo uso para evitar doble registro si el móvil reintenta por mala señal.

## Testing Strategy
- **Unit + Mock tests:**
  - `POST /api/invoices/ocr` con imagen de prueba (mock Gemini) verifica que **0 llamadas de escritura** llegan a Supabase y que los totales/desfase fiscal se calculan correctamente.
  - `POST /api/invoices/confirm` valida ambos modos: `compra_insumos` (con ítems y unidades de compra) y `gasto_general` (con categorías válidas `servicios|nomina|proveedores|alquiler|mantenimiento|marketing|impuestos|otros`).
  - Reenviar el mismo `draft_id` retorna HTTP 409 Conflict (protección contra doble clic/reintento).

## Boundaries
- **Always:** Validar tipos, montos positivos, categoría y UUIDs; subir comprobante a `comprobantes-gastos` y persistir solo tras `POST /api/invoices/confirm`.
- **Ask first:** Modificar archivos dentro de `la-parada-del-sabor` (por ej. añadir `SUPABASE_SERVICE_ROLE_KEY` o crear `/api/remote/gastos/*`); cambiar esquema SQL en Supabase.
- **Never:** Auto-insertar `proveedores` o `insumos` durante la fase de OCR antes de la confirmación del usuario.

## Success Criteria
1. Subir una foto de factura devuelve un borrador estructurado editable (modo Compra de Insumos o Gasto General) sin crear ningún registro en Supabase hasta confirmar.
2. El usuario puede editar proveedor, fecha, tasa/montos, categoría o ítems en la Web UI y confirmar con 1 toque.
3. Doble envío del mismo borrador no duplica la compra ni el gasto.

## Out of Scope (Deferred)
- Edición de facturas ya confirmadas históricamente (se gestiona desde la app principal de `la-parada-del-sabor`).
- Procesamiento en lote de múltiples facturas en un solo envío.

## Open Questions
- Resuelto (**Opción A + Vercel**): `Control-Remoto-Agy` enviará la imagen/borrador vía HTTPS hacia dos endpoints internos protegidos en `la-parada-del-sabor` desplegado en Vercel (`/api/remote/gastos/ocr-preview` y `/api/remote/gastos/confirm`), usando `SABOR_BASE_URL` + `REMOTE_API_SECRET` en `mewtwo.env` y `SUPABASE_SERVICE_ROLE_KEY` + `REMOTE_API_SECRET` en `la-parada-del-sabor` (Vercel / `.env.local`).
