from __future__ import annotations

import base64
import math
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import ValidationError
from starlette.datastructures import UploadFile

from app.auth import require_auth
from app.invoices.sabor_client import (
    MAX_IMAGE_BYTES,
    SaborClient,
    SaborClientError,
    SaborUpstreamError,
    validate_base64_image,
)
from app.invoices.schemas import (
    ConfirmInvoiceRequest,
    OcrJsonRequest,
    normalize_mime_type,
)

router = APIRouter()

DraftStatus = Literal["pending", "in_flight", "confirmed"]
DEFAULT_DRAFT_TTL_SECONDS = 3600.0
DEFAULT_MAX_DRAFTS = 200


class DraftNotFoundError(Exception):
    pass


class DraftConflictError(Exception):
    pass


@dataclass
class InvoiceDraft:
    draft_id: str
    image_base64: str
    mime_type: str
    preview: dict[str, Any]
    status: DraftStatus = "pending"
    created_at: float = field(default_factory=time.monotonic)
    confirm_result: dict[str, Any] | None = None


class DraftStore:
    """Thread-safe, TTL-bounded in-memory store for single-use OCR invoice drafts."""

    def __init__(
        self,
        *,
        ttl_seconds: float = DEFAULT_DRAFT_TTL_SECONDS,
        max_drafts: int = DEFAULT_MAX_DRAFTS,
    ) -> None:
        self._ttl_seconds = ttl_seconds
        self._max_drafts = max_drafts
        self._lock = threading.Lock()
        self._drafts: dict[str, InvoiceDraft] = {}

    def _purge_expired_locked(self, now: float) -> None:
        expired = [
            draft_id
            for draft_id, draft in self._drafts.items()
            if (now - draft.created_at) >= self._ttl_seconds
        ]
        for draft_id in expired:
            self._drafts.pop(draft_id, None)

    def create(
        self,
        *,
        image_base64: str,
        mime_type: str,
        preview: dict[str, Any],
    ) -> InvoiceDraft:
        now = time.monotonic()
        draft_id = uuid.uuid4().hex
        draft = InvoiceDraft(
            draft_id=draft_id,
            image_base64=image_base64,
            mime_type=mime_type,
            preview=preview,
            status="pending",
            created_at=now,
        )
        with self._lock:
            self._purge_expired_locked(now)
            while len(self._drafts) >= self._max_drafts:
                oldest_key = next(iter(self._drafts))
                self._drafts.pop(oldest_key, None)
            self._drafts[draft_id] = draft
        return draft

    def get(self, draft_id: str) -> InvoiceDraft:
        now = time.monotonic()
        with self._lock:
            self._purge_expired_locked(now)
            draft = self._drafts.get(draft_id)
            if draft is None:
                raise DraftNotFoundError("Borrador no encontrado o expirado.")
            return InvoiceDraft(
                draft_id=draft.draft_id,
                image_base64=draft.image_base64,
                mime_type=draft.mime_type,
                preview=draft.preview,
                status=draft.status,
                created_at=draft.created_at,
                confirm_result=draft.confirm_result,
            )

    def claim(self, draft_id: str) -> InvoiceDraft:
        """Atomically transition a `pending` draft to `in_flight`."""
        now = time.monotonic()
        with self._lock:
            self._purge_expired_locked(now)
            draft = self._drafts.get(draft_id)
            if draft is None:
                raise DraftNotFoundError("Borrador no encontrado o expirado.")
            if draft.status != "pending":
                raise DraftConflictError(
                    f"El borrador ya fue procesado o está en curso (estado: {draft.status})."
                )
            draft.status = "in_flight"
            return InvoiceDraft(
                draft_id=draft.draft_id,
                image_base64=draft.image_base64,
                mime_type=draft.mime_type,
                preview=draft.preview,
                status=draft.status,
                created_at=draft.created_at,
                confirm_result=draft.confirm_result,
            )

    def mark_confirmed(self, draft_id: str, result: dict[str, Any]) -> None:
        with self._lock:
            draft = self._drafts.get(draft_id)
            if draft is not None:
                draft.status = "confirmed"
                draft.confirm_result = result

    def reset_pending(self, draft_id: str) -> None:
        with self._lock:
            draft = self._drafts.get(draft_id)
            if draft is not None and draft.status == "in_flight":
                draft.status = "pending"


def get_sabor_client(request: Request) -> SaborClient:
    """Resolve `SaborClient` from `app.state` or create a default instance."""
    client = getattr(request.app.state, "sabor_client", None)
    if isinstance(client, SaborClient):
        return client
    client = SaborClient()
    request.app.state.sabor_client = client
    return client


def get_draft_store(request: Request) -> DraftStore:
    """Resolve `DraftStore` from `app.state` or create a default instance."""
    store = getattr(request.app.state, "draft_store", None)
    if isinstance(store, DraftStore):
        return store
    store = DraftStore()
    request.app.state.draft_store = store
    return store


async def _parse_ocr_input(request: Request) -> tuple[str, str, float | None]:
    """Extract and validate `(image_base64, mime_type, tasa_bcv)` from multipart or JSON."""
    content_type = (request.headers.get("content-type") or "").lower()

    if "multipart/form-data" in content_type:
        form = await request.form()
        file_entry = form.get("file") or form.get("image")
        if not isinstance(file_entry, UploadFile):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Debe adjuntar un archivo de imagen en el campo 'file'.",
            )

        raw_bytes = await file_entry.read()
        if not raw_bytes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="El archivo de imagen está vacío.",
            )
        if len(raw_bytes) > MAX_IMAGE_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=(
                    f"La imagen supera el límite de "
                    f"{MAX_IMAGE_BYTES // (1024 * 1024)} MB permitido."
                ),
            )

        form_mime = form.get("mime_type") or form.get("mimeType")
        upload_mime = (file_entry.content_type or "").strip()
        raw_mime = (
            str(form_mime).strip()
            if isinstance(form_mime, str) and form_mime.strip()
            else upload_mime
        )
        try:
            normalized_mime = normalize_mime_type(raw_mime or "image/jpeg")
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc

        tasa_bcv: float | None = None
        raw_tasa = form.get("tasa_bcv") or form.get("tasaBcv")
        if isinstance(raw_tasa, str) and raw_tasa.strip():
            try:
                parsed_tasa = float(raw_tasa.strip())
                if not math.isfinite(parsed_tasa) or parsed_tasa <= 0:
                    raise ValueError("tasa_bcv must be positive and finite")
                tasa_bcv = parsed_tasa
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="tasa_bcv debe ser un número mayor a 0.",
                ) from exc

        encoded = base64.b64encode(raw_bytes).decode("ascii")
        return encoded, normalized_mime, tasa_bcv

    try:
        raw_json = await request.json()
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cuerpo inválido. Envía multipart/form-data o JSON válido.",
        ) from exc

    try:
        parsed = OcrJsonRequest.model_validate(raw_json)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=exc.errors()[0].get("msg", "Solicitud JSON inválida."),
        ) from exc

    try:
        clean_b64, normalized_mime, _ = validate_base64_image(
            parsed.image_base64,
            mime_type=parsed.mime_type,
        )
    except SaborClientError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    return clean_b64, normalized_mime, parsed.tasa_bcv


@router.post("/api/invoices/ocr")
async def ocr_invoice_preview(
    request: Request,
    _user: Annotated[str, Depends(require_auth)],
    sabor_client: Annotated[SaborClient, Depends(get_sabor_client)],
    draft_store: Annotated[DraftStore, Depends(get_draft_store)],
) -> dict[str, Any]:
    """Run read-only OCR preview via La Parada del Sabor and store a single-use draft."""
    image_base64, mime_type, tasa_bcv = await _parse_ocr_input(request)

    try:
        preview = await sabor_client.ocr_preview(
            image_base64=image_base64,
            mime_type=mime_type,
            tasa_bcv=tasa_bcv,
        )
    except SaborClientError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    draft = draft_store.create(
        image_base64=image_base64,
        mime_type=mime_type,
        preview=preview,
    )
    return {
        "draft_id": draft.draft_id,
        "status": draft.status,
        "mime_type": draft.mime_type,
        "preview": draft.preview,
    }


@router.post("/api/invoices/confirm")
async def confirm_invoice(
    body: ConfirmInvoiceRequest,
    _user: Annotated[str, Depends(require_auth)],
    sabor_client: Annotated[SaborClient, Depends(get_sabor_client)],
    draft_store: Annotated[DraftStore, Depends(get_draft_store)],
) -> dict[str, Any]:
    """Atomically claim a draft and commit it to La Parada del Sabor."""
    try:
        draft = draft_store.claim(body.draft_id)
    except DraftNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except DraftConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    payload_dict = body.payload.model_dump(mode="json", exclude_none=True)
    create_proveedor_dict = (
        body.create_proveedor.model_dump(mode="json", exclude_none=True)
        if body.create_proveedor is not None
        else None
    )
    create_insumos_list = (
        [item.model_dump(mode="json", exclude_none=True) for item in body.create_insumos]
        if body.create_insumos is not None
        else None
    )

    try:
        result = await sabor_client.confirm(
            mode=body.mode,
            image_base64=draft.image_base64,
            mime_type=draft.mime_type,
            create_proveedor=create_proveedor_dict,
            create_insumos=create_insumos_list,
            payload=payload_dict,
        )
    except SaborUpstreamError as exc:
        if exc.status_code == status.HTTP_400_BAD_REQUEST:
            draft_store.reset_pending(body.draft_id)
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except SaborClientError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    draft_store.mark_confirmed(body.draft_id, result)
    return {
        "draft_id": body.draft_id,
        "status": "confirmed",
        "result": result,
    }


@router.get("/api/invoices/drafts/{draft_id}")
async def get_invoice_draft(
    draft_id: str,
    _user: Annotated[str, Depends(require_auth)],
    draft_store: Annotated[DraftStore, Depends(get_draft_store)],
) -> dict[str, Any]:
    """Return current status and preview for a stored invoice draft."""
    try:
        draft = draft_store.get(draft_id)
    except DraftNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    return {
        "draft_id": draft.draft_id,
        "status": draft.status,
        "mime_type": draft.mime_type,
        "preview": draft.preview,
        "result": draft.confirm_result,
    }
