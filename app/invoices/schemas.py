from __future__ import annotations

import datetime as dt
import math
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SUPPORTED_IMAGE_MIMES = frozenset({"image/jpeg", "image/png", "image/webp"})
CATEGORIAS_GASTO_VALIDAS = frozenset(
    {
        "servicios",
        "nomina",
        "proveedores",
        "alquiler",
        "mantenimiento",
        "marketing",
        "impuestos",
        "otros",
    }
)

CategoriaGasto = Literal[
    "servicios",
    "nomina",
    "proveedores",
    "alquiler",
    "mantenimiento",
    "marketing",
    "impuestos",
    "otros",
]

_FECHA_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def normalize_mime_type(raw_mime: str | None) -> str:
    """Normalize and validate an image MIME type (`image/jpg` -> `image/jpeg`)."""
    mime = (raw_mime or "").split(";", 1)[0].strip().lower()
    if mime == "image/jpg":
        mime = "image/jpeg"
    if mime not in SUPPORTED_IMAGE_MIMES:
        raise ValueError(
            "Formato de imagen no soportado. Usa JPEG, PNG o WEBP."
        )
    return mime


def _validate_fecha_iso(value: str) -> str:
    cleaned = value.strip()
    if not _FECHA_RE.match(cleaned):
        raise ValueError("La fecha debe tener formato YYYY-MM-DD.")
    try:
        dt.date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValueError("La fecha no es una fecha calendario válida.") from exc
    return cleaned


def _validate_positive_finite(value: float, field_name: str) -> float:
    if isinstance(value, bool) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{field_name} debe ser un número finito mayor a 0.")
    return value


def _validate_non_negative_finite(value: float, field_name: str) -> float:
    if isinstance(value, bool) or not math.isfinite(value) or value < 0:
        raise ValueError(f"{field_name} debe ser un número finito mayor o igual a 0.")
    return value


def _require_non_empty(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} no puede estar vacío.")
    return cleaned


class OcrJsonRequest(BaseModel):
    """JSON request body for `POST /api/invoices/ocr`."""

    image_base64: str
    mime_type: str | None = None
    tasa_bcv: float | None = None

    @field_validator("image_base64")
    @classmethod
    def validate_image_base64(cls, v: str) -> str:
        return _require_non_empty(v, "image_base64")

    @field_validator("mime_type")
    @classmethod
    def validate_mime_type(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        return normalize_mime_type(v)

    @field_validator("tasa_bcv")
    @classmethod
    def validate_tasa_bcv(cls, v: float | None) -> float | None:
        if v is None:
            return None
        return _validate_positive_finite(v, "tasa_bcv")


class OcrPreviewItem(BaseModel):
    model_config = ConfigDict(extra="allow")

    insumo_id: str | None = None
    nombre_extraido: str
    cantidad: float
    unidad: str
    precio_unitario: float | None = None
    monto_extraido: float
    monto_usd: float = 0.0
    categoria_sugerida: str = "General"
    unidad_base: str = "und"
    es_nuevo: bool = False


class OcrPreviewResponse(BaseModel):
    """Structured read-only preview returned by `la-parada-del-sabor`."""

    model_config = ConfigDict(extra="allow")

    ok: bool = True
    mode_suggestion: Literal["compra_insumos", "gasto_general"]
    proveedor: dict[str, Any] = Field(default_factory=dict)
    fecha: str
    tasa_bcv: float
    numero_factura: str = ""
    moneda_detectada: str = "USD"
    items: list[OcrPreviewItem] = Field(default_factory=list)
    totales: dict[str, Any] = Field(default_factory=dict)
    categorias_validas: list[str] = Field(default_factory=list)
    cuentas_disponibles: list[dict[str, Any]] = Field(default_factory=list)
    proveedores_disponibles: list[dict[str, Any]] = Field(default_factory=list)
    insumos_disponibles: list[dict[str, Any]] = Field(default_factory=list)


class GastoNoInventariableItem(BaseModel):
    nombre: str
    total_usd: float

    @field_validator("nombre")
    @classmethod
    def validate_nombre(cls, v: str) -> str:
        return _require_non_empty(v, "nombre")

    @field_validator("total_usd")
    @classmethod
    def validate_total_usd(cls, v: float) -> float:
        return _validate_positive_finite(v, "total_usd")


class CompraInsumoItem(BaseModel):
    insumo_id: str | None = None
    insumo_nombre: str
    cantidad_comprada: float
    unidad_compra: str
    factor_conversion: float = 1.0
    total_usd: float
    crear_insumo: bool = False
    categoria_sugerida: str | None = None
    unidad_medida: str | None = None

    @field_validator("insumo_nombre")
    @classmethod
    def validate_insumo_nombre(cls, v: str) -> str:
        return _require_non_empty(v, "insumo_nombre")

    @field_validator("unidad_compra")
    @classmethod
    def validate_unidad_compra(cls, v: str) -> str:
        return _require_non_empty(v, "unidad_compra")

    @field_validator("cantidad_comprada")
    @classmethod
    def validate_cantidad_comprada(cls, v: float) -> float:
        return _validate_positive_finite(v, "cantidad_comprada")

    @field_validator("factor_conversion")
    @classmethod
    def validate_factor_conversion(cls, v: float) -> float:
        return _validate_positive_finite(v, "factor_conversion")

    @field_validator("total_usd")
    @classmethod
    def validate_total_usd(cls, v: float) -> float:
        return _validate_positive_finite(v, "total_usd")


class DraftCompraInsumos(BaseModel):
    fecha: str
    proveedor_id: str | None = None
    tasa_bcv: float
    total_usd: float
    total_bs: float | None = None
    cuenta_id: str | None = None
    cuenta_origen: str | None = None
    numero_factura: str | None = None
    comprobante_url: str | None = None
    notas: str | None = None
    items: list[CompraInsumoItem] = Field(default_factory=list)
    gastos_no_inventariables: list[GastoNoInventariableItem] = Field(default_factory=list)

    @field_validator("fecha")
    @classmethod
    def validate_fecha(cls, v: str) -> str:
        return _validate_fecha_iso(v)

    @field_validator("tasa_bcv")
    @classmethod
    def validate_tasa_bcv(cls, v: float) -> float:
        return _validate_positive_finite(v, "tasa_bcv")

    @field_validator("total_usd")
    @classmethod
    def validate_total_usd(cls, v: float) -> float:
        return _validate_positive_finite(v, "total_usd")

    @field_validator("total_bs")
    @classmethod
    def validate_total_bs(cls, v: float | None) -> float | None:
        if v is None:
            return None
        return _validate_non_negative_finite(v, "total_bs")

    @model_validator(mode="after")
    def validate_has_lines(self) -> DraftCompraInsumos:
        if not self.items and not self.gastos_no_inventariables:
            raise ValueError(
                "Debe incluir al menos un ítem de insumo o un gasto no inventariable."
            )
        return self


class DraftGastoGeneral(BaseModel):
    fecha: str
    categoria: CategoriaGasto
    subcategoria: str | None = None
    descripcion: str
    beneficiario: str | None = None
    proveedor_id: str | None = None
    monto_usd: float
    monto_bs: float | None = None
    tasa_bcv: float | None = None
    cuenta_origen: str | None = None
    cuenta_id: str | None = None
    metodo_pago: str | None = None
    numero_factura: str | None = None
    comprobante_url: str | None = None
    estado: Literal["pagado", "pendiente", "anulado"] | None = None
    notas: str | None = None

    @field_validator("fecha")
    @classmethod
    def validate_fecha(cls, v: str) -> str:
        return _validate_fecha_iso(v)

    @field_validator("descripcion")
    @classmethod
    def validate_descripcion(cls, v: str) -> str:
        return _require_non_empty(v, "descripcion")

    @field_validator("monto_usd")
    @classmethod
    def validate_monto_usd(cls, v: float) -> float:
        return _validate_positive_finite(v, "monto_usd")

    @field_validator("monto_bs")
    @classmethod
    def validate_monto_bs(cls, v: float | None) -> float | None:
        if v is None:
            return None
        return _validate_non_negative_finite(v, "monto_bs")

    @field_validator("tasa_bcv")
    @classmethod
    def validate_tasa_bcv(cls, v: float | None) -> float | None:
        if v is None:
            return None
        return _validate_positive_finite(v, "tasa_bcv")


class CreateProveedorInput(BaseModel):
    nombre: str
    rif: str | None = None
    direccion: str | None = None
    telefono: str | None = None
    contacto: str | None = None

    @field_validator("nombre")
    @classmethod
    def validate_nombre(cls, v: str) -> str:
        cleaned = _require_non_empty(v, "nombre")
        if len(cleaned) < 2:
            raise ValueError("El nombre del proveedor debe tener al menos 2 caracteres.")
        return cleaned


class CreateInsumoInput(BaseModel):
    nombre: str
    unidad_medida: str | None = None
    categoria_insumo: str | None = None
    costo_unitario_usd: float | None = None

    @field_validator("nombre")
    @classmethod
    def validate_nombre(cls, v: str) -> str:
        return _require_non_empty(v, "nombre")

    @field_validator("costo_unitario_usd")
    @classmethod
    def validate_costo_unitario_usd(cls, v: float | None) -> float | None:
        if v is None:
            return None
        return _validate_non_negative_finite(v, "costo_unitario_usd")


class ConfirmInvoiceRequest(BaseModel):
    """Request body for `POST /api/invoices/confirm`."""

    draft_id: str
    mode: Literal["compra_insumos", "gasto_general"]
    create_proveedor: CreateProveedorInput | None = None
    create_insumos: list[CreateInsumoInput] | None = None
    payload: DraftCompraInsumos | DraftGastoGeneral

    @field_validator("draft_id")
    @classmethod
    def validate_draft_id(cls, v: str) -> str:
        return _require_non_empty(v, "draft_id")

    @model_validator(mode="before")
    @classmethod
    def validate_payload_matches_mode(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        mode = data.get("mode")
        raw_payload = data.get("payload")
        if mode == "compra_insumos" and isinstance(raw_payload, dict):
            data = {**data, "payload": DraftCompraInsumos.model_validate(raw_payload)}
        elif mode == "gasto_general" and isinstance(raw_payload, dict):
            data = {**data, "payload": DraftGastoGeneral.model_validate(raw_payload)}
        return data

    @model_validator(mode="after")
    def ensure_payload_type(self) -> ConfirmInvoiceRequest:
        if self.mode == "compra_insumos" and not isinstance(
            self.payload, DraftCompraInsumos
        ):
            raise ValueError("El payload debe corresponder a compra_insumos.")
        if self.mode == "gasto_general" and not isinstance(
            self.payload, DraftGastoGeneral
        ):
            raise ValueError("El payload debe corresponder a gasto_general.")
        return self
