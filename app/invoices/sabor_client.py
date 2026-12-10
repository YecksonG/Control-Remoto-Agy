from __future__ import annotations

import base64
import binascii
from typing import Any

import httpx

from app.config import get_settings
from app.invoices.schemas import normalize_mime_type

MAX_IMAGE_BYTES = 4 * 1024 * 1024  # 4 MB cap for Vercel Route Handlers
DEFAULT_TIMEOUT_SECONDS = 45.0


class SaborClientError(Exception):
    """Base error raised by `SaborClient` with an associated HTTP status code."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class SaborConfigError(SaborClientError):
    def __init__(self, detail: str) -> None:
        super().__init__(503, detail)


class SaborValidationError(SaborClientError):
    def __init__(self, detail: str) -> None:
        super().__init__(400, detail)


class SaborPayloadTooLargeError(SaborClientError):
    def __init__(self, detail: str) -> None:
        super().__init__(413, detail)


class SaborTimeoutError(SaborClientError):
    def __init__(self, detail: str) -> None:
        super().__init__(504, detail)


class SaborNetworkError(SaborClientError):
    def __init__(self, detail: str) -> None:
        super().__init__(502, detail)


class SaborUpstreamError(SaborClientError):
    pass


def strip_data_url_prefix(raw_base64: str) -> tuple[str, str | None]:
    """Strip an optional `data:<mime>;base64,` prefix and return `(base64, mime)`."""
    cleaned = raw_base64.strip()
    if cleaned.startswith("data:") and ";base64," in cleaned:
        header, payload = cleaned.split(";base64,", 1)
        detected_mime = header[5:].strip() or None
        return payload.strip(), detected_mime
    return cleaned, None


def validate_base64_image(
    image_base64: str,
    mime_type: str | None = None,
    max_bytes: int = MAX_IMAGE_BYTES,
) -> tuple[str, str, int]:
    """Validate base64 image content, MIME type, and 4 MB size cap."""
    clean_b64, detected_mime = strip_data_url_prefix(image_base64)
    effective_mime = mime_type if (mime_type and mime_type.strip()) else detected_mime
    try:
        normalized_mime = normalize_mime_type(effective_mime or "image/jpeg")
    except ValueError as exc:
        raise SaborValidationError(str(exc)) from exc

    compact_b64 = "".join(clean_b64.split())
    if not compact_b64:
        raise SaborValidationError("La imagen enviada está vacía.")

    try:
        raw_bytes = base64.b64decode(compact_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise SaborValidationError("La imagen en base64 no es válida.") from exc

    if not raw_bytes:
        raise SaborValidationError("La imagen enviada está vacía.")
    if len(raw_bytes) > max_bytes:
        raise SaborPayloadTooLargeError(
            f"La imagen supera el límite de {max_bytes // (1024 * 1024)} MB permitido."
        )

    return compact_b64, normalized_mime, len(raw_bytes)


class SaborClient:
    """Async HTTP client bridging `Control-Remoto-Agy` to `la-parada-del-sabor` on Vercel."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        remote_api_secret: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_image_bytes: int = MAX_IMAGE_BYTES,
    ) -> None:
        self._base_url = base_url
        self._remote_api_secret = remote_api_secret
        self._transport = transport
        self._timeout = timeout
        self._max_image_bytes = max_image_bytes

    def _resolve_config(self) -> tuple[str, str]:
        settings = get_settings()
        base_url = (
            self._base_url if self._base_url is not None else settings.sabor_base_url
        ).strip().rstrip("/")
        secret = (
            self._remote_api_secret
            if self._remote_api_secret is not None
            else settings.remote_api_secret
        ).strip()
        if not base_url or not secret:
            raise SaborConfigError(
                "Integración con La Parada del Sabor no configurada "
                "(falta SABOR_BASE_URL o REMOTE_API_SECRET)."
            )
        return base_url, secret

    async def _post_json(
        self, path: str, body: dict[str, Any]
    ) -> dict[str, Any]:
        base_url, secret = self._resolve_config()
        headers = {
            "Authorization": f"Bearer {secret}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        try:
            async with httpx.AsyncClient(
                base_url=base_url,
                transport=self._transport,
                timeout=self._timeout,
            ) as client:
                response = await client.post(path, json=body, headers=headers)
        except httpx.TimeoutException as exc:
            raise SaborTimeoutError(
                "Tiempo de espera agotado al comunicar con La Parada del Sabor."
            ) from exc
        except httpx.RequestError as exc:
            raise SaborNetworkError(
                f"Error de red al comunicar con La Parada del Sabor: {exc}"
            ) from exc

        if response.status_code >= 400:
            detail = self._extract_error_detail(response)
            raise SaborUpstreamError(response.status_code, detail)

        try:
            data = response.json()
        except ValueError as exc:
            raise SaborNetworkError(
                "La Parada del Sabor devolvió una respuesta JSON inválida."
            ) from exc

        if not isinstance(data, dict):
            raise SaborNetworkError(
                "La Parada del Sabor devolvió un formato de respuesta inesperado."
            )
        return data

    @staticmethod
    def _extract_error_detail(response: httpx.Response) -> str:
        try:
            payload = response.json()
        except ValueError:
            payload = None

        if isinstance(payload, dict):
            for key in ("error", "detail", "message"):
                val = payload.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()

        text = response.text.strip()
        if text:
            return text[:500]
        return f"Error upstream HTTP {response.status_code}"

    async def ocr_preview(
        self,
        *,
        image_base64: str,
        mime_type: str | None = None,
        tasa_bcv: float | None = None,
    ) -> dict[str, Any]:
        """Send an invoice image to `/api/remote/gastos/ocr-preview` (read-only)."""
        clean_b64, normalized_mime, _ = validate_base64_image(
            image_base64,
            mime_type=mime_type,
            max_bytes=self._max_image_bytes,
        )
        body: dict[str, Any] = {
            "imageBase64": clean_b64,
            "mimeType": normalized_mime,
        }
        if tasa_bcv is not None:
            body["tasaBcv"] = tasa_bcv

        return await self._post_json("/api/remote/gastos/ocr-preview", body)

    async def confirm(
        self,
        *,
        mode: str,
        image_base64: str | None,
        mime_type: str | None,
        create_proveedor: dict[str, Any] | None,
        create_insumos: list[dict[str, Any]] | None,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Commit a confirmed invoice draft to `/api/remote/gastos/confirm`."""
        body: dict[str, Any] = {
            "mode": mode,
            "payload": payload,
        }
        if image_base64:
            clean_b64, normalized_mime, _ = validate_base64_image(
                image_base64,
                mime_type=mime_type,
                max_bytes=self._max_image_bytes,
            )
            body["imageBase64"] = clean_b64
            body["mimeType"] = normalized_mime
        if create_proveedor is not None:
            body["create_proveedor"] = create_proveedor
        if create_insumos is not None:
            body["create_insumos"] = create_insumos

        return await self._post_json("/api/remote/gastos/confirm", body)
