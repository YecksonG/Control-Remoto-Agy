from __future__ import annotations

import asyncio
import base64
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.auth import SESSION_COOKIE_NAME, create_session_token, hash_pin
from app.invoices.router import DraftStore
from app.invoices.sabor_client import MAX_IMAGE_BYTES, SaborClient
from app.main import app


def _configure_auth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(os, "environ", os.environ.copy())
    monkeypatch.setenv("MEWTWO_ENV_FILE", str(tmp_path / "nonexistent.env"))
    salt = "testsalt1234"
    secret = "test-session-secret-0123456789abcdef"
    monkeypatch.setenv("MEWTWO_PIN_HASH", hash_pin("123456", salt, iterations=10_000))
    monkeypatch.setenv("MEWTWO_PIN_SALT", salt)
    monkeypatch.setenv("MEWTWO_SESSION_SECRET", secret)
    monkeypatch.setenv("SABOR_BASE_URL", "https://sabor.example.vercel.app")
    monkeypatch.setenv("REMOTE_API_SECRET", "super-secret-remote-token")
    return create_session_token(secret)


def _sample_preview() -> dict[str, Any]:
    return {
        "ok": True,
        "mode_suggestion": "compra_insumos",
        "proveedor": {"nombre": "Distribuidora Centro", "rif": "J-12345678-9"},
        "fecha": "2026-12-10",
        "tasa_bcv": 45.5,
        "numero_factura": "FAC-00123",
        "moneda_detectada": "USD",
        "items": [
            {
                "insumo_id": "11111111-1111-1111-1111-111111111111",
                "nombre_extraido": "Harina PAN",
                "cantidad": 10,
                "unidad": "kg",
                "precio_unitario": 1.2,
                "monto_extraido": 12.0,
                "monto_usd": 12.0,
                "categoria_sugerida": "Viveres",
                "unidad_base": "g",
                "es_nuevo": False,
            }
        ],
        "totales": {
            "total_factura_detectado": 12.0,
            "total_usd": 12.0,
            "total_bs": 546.0,
        },
        "categorias_validas": [
            "servicios",
            "nomina",
            "proveedores",
            "alquiler",
            "mantenimiento",
            "marketing",
            "impuestos",
            "otros",
        ],
    }


@pytest.fixture
def invoice_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[dict[str, Any]]:
    token = _configure_auth(tmp_path, monkeypatch)
    prev_sabor_client = getattr(app.state, "sabor_client", None)
    prev_draft_store = getattr(app.state, "draft_store", None)

    draft_store = DraftStore()
    app.state.draft_store = draft_store

    def set_transport(
        handler: Any,
        *,
        base_url: str | None = None,
        secret: str | None = None,
        timeout: float = 10.0,
    ) -> SaborClient:
        client = SaborClient(
            base_url=base_url,
            remote_api_secret=secret,
            transport=httpx.MockTransport(handler),
            timeout=timeout,
        )
        app.state.sabor_client = client
        return client

    try:
        with TestClient(app) as test_client:
            test_client.cookies.set(SESSION_COOKIE_NAME, token)
            yield {
                "client": test_client,
                "token": token,
                "draft_store": draft_store,
                "set_transport": set_transport,
            }
    finally:
        app.state.sabor_client = prev_sabor_client
        app.state.draft_store = prev_draft_store


def test_invoice_endpoints_require_auth(invoice_env: dict[str, Any]) -> None:
    with TestClient(app) as unauth_client:
        r1 = unauth_client.post(
            "/api/invoices/ocr",
            json={"image_base64": base64.b64encode(b"abc").decode(), "mime_type": "image/jpeg"},
        )
        r2 = unauth_client.post(
            "/api/invoices/confirm",
            json={
                "draft_id": "abc",
                "mode": "gasto_general",
                "payload": {
                    "fecha": "2026-12-10",
                    "categoria": "servicios",
                    "descripcion": "Internet",
                    "monto_usd": 20.0,
                },
            },
        )
        r3 = unauth_client.get("/api/invoices/drafts/abc")

    assert r1.status_code == 401
    assert r2.status_code == 401
    assert r3.status_code == 401


def test_ocr_multipart_normalizes_image_jpg_and_stores_draft(
    invoice_env: dict[str, Any],
) -> None:
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(
            {
                "url": str(request.url),
                "auth": request.headers.get("authorization"),
                "body": json.loads(request.content.decode("utf-8")),
            }
        )
        return httpx.Response(200, json=_sample_preview())

    invoice_env["set_transport"](handler)
    client: TestClient = invoice_env["client"]

    raw_image = b"\xff\xd8\xff\xe0fake-jpeg-bytes"
    resp = client.post(
        "/api/invoices/ocr",
        files={"file": ("factura.jpg", raw_image, "image/jpg")},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "pending"
    assert data["mime_type"] == "image/jpeg"
    assert data["draft_id"]
    assert data["preview"]["numero_factura"] == "FAC-00123"

    assert len(captured) == 1
    assert captured[0]["url"] == "https://sabor.example.vercel.app/api/remote/gastos/ocr-preview"
    assert captured[0]["auth"] == "Bearer super-secret-remote-token"
    assert captured[0]["body"]["mimeType"] == "image/jpeg"
    assert captured[0]["body"]["imageBase64"] == base64.b64encode(raw_image).decode("ascii")

    draft_resp = client.get(f"/api/invoices/drafts/{data['draft_id']}")
    assert draft_resp.status_code == 200
    assert draft_resp.json()["status"] == "pending"
    assert draft_resp.json()["mime_type"] == "image/jpeg"


def test_ocr_json_data_url_and_mime_size_validation(
    invoice_env: dict[str, Any],
) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=_sample_preview())

    invoice_env["set_transport"](handler)
    client: TestClient = invoice_env["client"]

    # Oversized (> 4 MB) multipart rejected without calling upstream
    oversized = b"x" * (MAX_IMAGE_BYTES + 1)
    r_big = client.post(
        "/api/invoices/ocr",
        files={"file": ("big.png", oversized, "image/png")},
    )
    assert r_big.status_code == 413
    assert calls == 0

    # Oversized JSON rejected
    r_big_json = client.post(
        "/api/invoices/ocr",
        json={
            "image_base64": base64.b64encode(oversized).decode("ascii"),
            "mime_type": "image/png",
        },
    )
    assert r_big_json.status_code == 413
    assert calls == 0

    # Unsupported MIME rejected
    r_bad_mime = client.post(
        "/api/invoices/ocr",
        files={"file": ("doc.pdf", b"%PDF-1.4", "application/pdf")},
    )
    assert r_bad_mime.status_code == 400
    assert calls == 0

    # Valid JSON with data URL and image/jpg normalization
    raw_png = b"\x89PNG\r\n\x1a\nfake"
    b64_png = base64.b64encode(raw_png).decode("ascii")
    r_ok = client.post(
        "/api/invoices/ocr",
        json={"image_base64": f"data:image/jpg;base64,{b64_png}", "mime_type": "image/jpg"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["mime_type"] == "image/jpeg"
    assert calls == 1

    # Valid JSON with data URL and omitted mime_type preserves data URL MIME (image/png)
    r_data_mime = client.post(
        "/api/invoices/ocr",
        json={"image_base64": f"data:image/png;base64,{b64_png}"},
    )
    assert r_data_mime.status_code == 200
    assert r_data_mime.json()["mime_type"] == "image/png"
    assert calls == 2

    # Non-finite tasa_bcv in multipart form rejected with 400
    for bad_tasa in ("nan", "inf", "-inf", "0"):
        r_bad_tasa = client.post(
            "/api/invoices/ocr",
            files={"file": ("f.jpg", b"jpeg-data", "image/jpeg")},
            data={"tasa_bcv": bad_tasa},
        )
        assert r_bad_tasa.status_code == 400
    assert calls == 2


def test_confirm_compra_insumos_and_gasto_general(
    invoice_env: dict[str, Any],
) -> None:
    upstream_calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        upstream_calls.append({"path": request.url.path, "body": body})
        if request.url.path.endswith("/ocr-preview"):
            return httpx.Response(200, json=_sample_preview())
        if body["mode"] == "compra_insumos":
            return httpx.Response(
                200,
                json={"ok": True, "mode": "compra_insumos", "compra_id": "compra-123"},
            )
        return httpx.Response(
            200,
            json={"ok": True, "mode": "gasto_general", "gasto": {"id": "gasto-456"}},
        )

    invoice_env["set_transport"](handler)
    client: TestClient = invoice_env["client"]

    # 1. compra_insumos
    ocr1 = client.post(
        "/api/invoices/ocr",
        files={"file": ("f1.png", b"png-bytes-1", "image/png")},
    )
    draft_id_1 = ocr1.json()["draft_id"]

    confirm1 = client.post(
        "/api/invoices/confirm",
        json={
            "draft_id": draft_id_1,
            "mode": "compra_insumos",
            "create_proveedor": {"nombre": "Nuevo Proveedor C.A.", "rif": "J-99999999-0"},
            "payload": {
                "fecha": "2026-12-10",
                "tasa_bcv": 45.5,
                "total_usd": 14.5,
                "numero_factura": "FAC-00123",
                "items": [
                    {
                        "insumo_id": "11111111-1111-1111-1111-111111111111",
                        "insumo_nombre": "Harina PAN",
                        "cantidad_comprada": 10,
                        "unidad_compra": "kg",
                        "factor_conversion": 1000,
                        "total_usd": 12.0,
                    }
                ],
                "gastos_no_inventariables": [{"nombre": "Flete", "total_usd": 2.5}],
            },
        },
    )
    assert confirm1.status_code == 200
    assert confirm1.json()["status"] == "confirmed"
    assert confirm1.json()["result"]["compra_id"] == "compra-123"

    confirm_req_body = upstream_calls[1]["body"]
    assert confirm_req_body["mode"] == "compra_insumos"
    assert confirm_req_body["mimeType"] == "image/png"
    assert confirm_req_body["imageBase64"] == base64.b64encode(b"png-bytes-1").decode("ascii")
    assert confirm_req_body["create_proveedor"]["nombre"] == "Nuevo Proveedor C.A."

    # 2. gasto_general
    ocr2 = client.post(
        "/api/invoices/ocr",
        files={"file": ("f2.webp", b"webp-bytes-2", "image/webp")},
    )
    draft_id_2 = ocr2.json()["draft_id"]

    confirm2 = client.post(
        "/api/invoices/confirm",
        json={
            "draft_id": draft_id_2,
            "mode": "gasto_general",
            "payload": {
                "fecha": "2026-12-10",
                "categoria": "servicios",
                "descripcion": "Pago de internet fibra",
                "monto_usd": 35.0,
                "tasa_bcv": 45.5,
            },
        },
    )
    assert confirm2.status_code == 200
    assert confirm2.json()["status"] == "confirmed"
    assert confirm2.json()["result"]["gasto"]["id"] == "gasto-456"

    draft_check = client.get(f"/api/invoices/drafts/{draft_id_2}")
    assert draft_check.status_code == 200
    assert draft_check.json()["status"] == "confirmed"


def test_confirm_schema_validation_rejects_invalid_fields(
    invoice_env: dict[str, Any],
) -> None:
    client: TestClient = invoice_env["client"]

    # Bad calendar date
    r1 = client.post(
        "/api/invoices/confirm",
        json={
            "draft_id": "d1",
            "mode": "gasto_general",
            "payload": {
                "fecha": "2026-02-30",
                "categoria": "servicios",
                "descripcion": "Internet",
                "monto_usd": 10.0,
            },
        },
    )
    assert r1.status_code == 422

    # Invalid categoria
    r2 = client.post(
        "/api/invoices/confirm",
        json={
            "draft_id": "d1",
            "mode": "gasto_general",
            "payload": {
                "fecha": "2026-12-10",
                "categoria": "invalida",
                "descripcion": "Internet",
                "monto_usd": 10.0,
            },
        },
    )
    assert r2.status_code == 422

    # Empty descripcion / non-positive monto_usd
    r3 = client.post(
        "/api/invoices/confirm",
        json={
            "draft_id": "d1",
            "mode": "gasto_general",
            "payload": {
                "fecha": "2026-12-10",
                "categoria": "servicios",
                "descripcion": "   ",
                "monto_usd": 0,
            },
        },
    )
    assert r3.status_code == 422

    # compra_insumos with empty gastos_no_inventariables nombre or total_usd <= 0
    r4 = client.post(
        "/api/invoices/confirm",
        json={
            "draft_id": "d1",
            "mode": "compra_insumos",
            "payload": {
                "fecha": "2026-12-10",
                "tasa_bcv": 45.0,
                "total_usd": 10.0,
                "items": [],
                "gastos_no_inventariables": [{"nombre": "  ", "total_usd": 0}],
            },
        },
    )
    assert r4.status_code == 422


def test_duplicate_confirm_sequential_and_404_unknown(
    invoice_env: dict[str, Any],
) -> None:
    confirm_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal confirm_calls
        if request.url.path.endswith("/ocr-preview"):
            return httpx.Response(200, json=_sample_preview())
        confirm_calls += 1
        return httpx.Response(200, json={"ok": True, "gasto": {"id": "g-1"}})

    invoice_env["set_transport"](handler)
    client: TestClient = invoice_env["client"]

    assert (
        client.post(
            "/api/invoices/confirm",
            json={
                "draft_id": "nonexistent",
                "mode": "gasto_general",
                "payload": {
                    "fecha": "2026-12-10",
                    "categoria": "otros",
                    "descripcion": "Prueba",
                    "monto_usd": 5.0,
                },
            },
        ).status_code
        == 404
    )
    assert client.get("/api/invoices/drafts/nonexistent").status_code == 404

    ocr = client.post(
        "/api/invoices/ocr",
        files={"file": ("f.jpg", b"jpeg-data", "image/jpeg")},
    )
    draft_id = ocr.json()["draft_id"]

    payload = {
        "draft_id": draft_id,
        "mode": "gasto_general",
        "payload": {
            "fecha": "2026-12-10",
            "categoria": "otros",
            "descripcion": "Compra menor",
            "monto_usd": 5.0,
        },
    }
    first = client.post("/api/invoices/confirm", json=payload)
    second = client.post("/api/invoices/confirm", json=payload)

    assert first.status_code == 200
    assert second.status_code == 409
    assert confirm_calls == 1


@pytest.mark.anyio
async def test_duplicate_confirm_concurrent_returns_single_200_and_409(
    invoice_env: dict[str, Any],
) -> None:
    confirm_calls = 0
    entered_confirm = asyncio.Event()
    release_confirm = asyncio.Event()

    async def async_handler(request: httpx.Request) -> httpx.Response:
        nonlocal confirm_calls
        if request.url.path.endswith("/ocr-preview"):
            return httpx.Response(200, json=_sample_preview())
        confirm_calls += 1
        entered_confirm.set()
        await release_confirm.wait()
        return httpx.Response(200, json={"ok": True, "gasto": {"id": "g-concurrent"}})

    app.state.sabor_client = SaborClient(
        transport=httpx.MockTransport(async_handler),
        timeout=10.0,
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://testserver",
        cookies={SESSION_COOKIE_NAME: invoice_env["token"]},
    ) as ac:
        ocr = await ac.post(
            "/api/invoices/ocr",
            files={"file": ("f.jpg", b"jpeg-data", "image/jpeg")},
        )
        assert ocr.status_code == 200
        draft_id = ocr.json()["draft_id"]

        confirm_body = {
            "draft_id": draft_id,
            "mode": "gasto_general",
            "payload": {
                "fecha": "2026-12-10",
                "categoria": "servicios",
                "descripcion": "Electricidad",
                "monto_usd": 40.0,
            },
        }

        t1 = asyncio.create_task(ac.post("/api/invoices/confirm", json=confirm_body))
        await entered_confirm.wait()
        t2 = asyncio.create_task(ac.post("/api/invoices/confirm", json=confirm_body))
        await asyncio.sleep(0.02)
        release_confirm.set()

        r1, r2 = await asyncio.gather(t1, t2)

    statuses = sorted([r1.status_code, r2.status_code])
    assert statuses == [200, 409]
    assert confirm_calls == 1


def test_confirm_resets_to_pending_only_on_upstream_400(
    invoice_env: dict[str, Any],
) -> None:
    attempt = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempt
        if request.url.path.endswith("/ocr-preview"):
            return httpx.Response(200, json=_sample_preview())
        attempt += 1
        if attempt == 1:
            return httpx.Response(400, json={"ok": False, "error": "Proveedor requerido"})
        return httpx.Response(200, json={"ok": True, "gasto": {"id": "g-retry-ok"}})

    invoice_env["set_transport"](handler)
    client: TestClient = invoice_env["client"]

    ocr = client.post(
        "/api/invoices/ocr",
        files={"file": ("f.jpg", b"jpeg-data", "image/jpeg")},
    )
    draft_id = ocr.json()["draft_id"]

    body = {
        "draft_id": draft_id,
        "mode": "gasto_general",
        "payload": {
            "fecha": "2026-12-10",
            "categoria": "servicios",
            "descripcion": "Agua",
            "monto_usd": 15.0,
        },
    }
    first = client.post("/api/invoices/confirm", json=body)
    assert first.status_code == 400
    assert "Proveedor requerido" in first.json()["detail"]

    # Draft was reset to pending so retry succeeds
    assert client.get(f"/api/invoices/drafts/{draft_id}").json()["status"] == "pending"
    second = client.post("/api/invoices/confirm", json=body)
    assert second.status_code == 200
    assert second.json()["status"] == "confirmed"


def test_upstream_timeout_504_network_502_and_unconfigured_503(
    invoice_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    client: TestClient = invoice_env["client"]

    # 1. Timeout -> 504
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    invoice_env["set_transport"](timeout_handler)
    r_timeout = client.post(
        "/api/invoices/ocr",
        files={"file": ("f.jpg", b"jpeg-data", "image/jpeg")},
    )
    assert r_timeout.status_code == 504

    # 2. Network error -> 502
    def network_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    invoice_env["set_transport"](network_handler)
    r_net = client.post(
        "/api/invoices/ocr",
        files={"file": ("f.jpg", b"jpeg-data", "image/jpeg")},
    )
    assert r_net.status_code == 502

    # 3. Unconfigured SABOR_BASE_URL / REMOTE_API_SECRET -> 503
    monkeypatch.setenv("SABOR_BASE_URL", "")
    monkeypatch.setenv("REMOTE_API_SECRET", "")
    invoice_env["set_transport"](lambda req: httpx.Response(200, json={}))
    r_unconf = client.post(
        "/api/invoices/ocr",
        files={"file": ("f.jpg", b"jpeg-data", "image/jpeg")},
    )
    assert r_unconf.status_code == 503
