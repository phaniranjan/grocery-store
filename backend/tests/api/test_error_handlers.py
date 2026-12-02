from uuid import UUID

import pytest
from app.config import Settings
from app.core.exceptions import InsufficientStockError, TaxConfigurationUnconfirmedError
from app.main import create_app, resolve_request_id
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient


@pytest.mark.api
async def test_domain_exception_maps_to_standard_error_envelope(test_settings: Settings) -> None:
    app: FastAPI = create_app(settings=test_settings)

    @app.get("/_test/insufficient-stock")
    async def _raise_stock() -> None:
        raise InsufficientStockError(
            message="Only 2 units of Kerrygold Butter remain.",
            details=[{"product_id": "p-1", "available_qty": "2.000"}],
        )

    @app.get("/_test/tax-unconfirmed")
    async def _raise_tax() -> None:
        raise TaxConfigurationUnconfirmedError()

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        resp_stock = await client.get(
            "/_test/insufficient-stock", headers={"X-Request-ID": "req-abc_123.45"}
        )
        resp_tax = await client.get("/_test/tax-unconfirmed")

    assert resp_stock.status_code == 409
    assert resp_stock.headers["X-Request-ID"] == "req-abc_123.45"
    assert resp_stock.json() == {
        "error": {
            "code": "INSUFFICIENT_STOCK",
            "message": "Only 2 units of Kerrygold Butter remain.",
            "details": [{"product_id": "p-1", "available_qty": "2.000"}],
            "request_id": "req-abc_123.45",
        }
    }

    assert resp_tax.status_code == 422
    body_tax = resp_tax.json()
    assert body_tax["error"]["code"] == "TAX_CONFIGURATION_UNCONFIRMED"
    UUID(body_tax["error"]["request_id"])
    assert resp_tax.headers["X-Request-ID"] == body_tax["error"]["request_id"]


@pytest.mark.api
@pytest.mark.parametrize(
    "invalid_header",
    [
        "",
        "   ",
        "a" * 129,
        "bad id with spaces",
        "<script>alert(1)</script>",
    ],
)
async def test_invalid_http_request_id_header_is_replaced_with_uuid(
    test_settings: Settings, invalid_header: str
) -> None:
    app = create_app(settings=test_settings)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        response = await client.get("/health/live", headers={"X-Request-ID": invalid_header})

    assert response.status_code == 200
    generated = response.headers["X-Request-ID"]
    assert generated != invalid_header
    UUID(generated)


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_id",
    [
        None,
        "",
        "   ",
        "a" * 129,
        "bad\nid",
        "bad\rid",
        "bad\x00id",
        "bad\x1fid",
        "bad-€-unicode",
        "bad id with spaces",
    ],
)
def test_resolve_request_id_rejects_control_chars_unicode_and_oversized_values(
    bad_id: str | None,
) -> None:
    resolved = resolve_request_id(bad_id)
    assert resolved != bad_id
    UUID(resolved)
    assert resolve_request_id("req_01J:trace-1.2") == "req_01J:trace-1.2"
    assert resolve_request_id("a" * 128) == "a" * 128
