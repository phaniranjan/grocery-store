import pytest
from app.api.error_handlers import register_exception_handlers
from app.config import Settings
from app.core.exceptions import InsufficientStockError, TaxConfigurationUnconfirmedError
from app.main import create_app
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient


@pytest.mark.api
async def test_domain_exception_maps_to_standard_error_envelope(test_settings: Settings) -> None:
    app: FastAPI = create_app(settings=test_settings)
    register_exception_handlers(app)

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
            "/_test/insufficient-stock", headers={"X-Request-ID": "req-abc-123"}
        )
        resp_tax = await client.get("/_test/tax-unconfirmed")

    assert resp_stock.status_code == 409
    assert resp_stock.headers["X-Request-ID"] == "req-abc-123"
    assert resp_stock.json() == {
        "error": {
            "code": "INSUFFICIENT_STOCK",
            "message": "Only 2 units of Kerrygold Butter remain.",
            "details": [{"product_id": "p-1", "available_qty": "2.000"}],
            "request_id": "req-abc-123",
        }
    }

    assert resp_tax.status_code == 422
    body_tax = resp_tax.json()
    assert body_tax["error"]["code"] == "TAX_CONFIGURATION_UNCONFIRMED"
    assert body_tax["error"]["request_id"]
