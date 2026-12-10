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
    assert resp_stock.headers["X-Correlation-ID"] == "req-abc_123.45"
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
    assert resp_tax.headers["X-Correlation-ID"] == body_tax["error"]["request_id"]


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


@pytest.mark.api
async def test_unhandled_exception_returns_standard_500_envelope() -> None:
    prod_like_settings = Settings(
        app_name="grocery-commerce-test",
        app_env="test",
        app_debug=False,
        database_url="postgresql+asyncpg://grocery_user:grocery_test_password@localhost:5432/grocery_store_test",
    )
    app: FastAPI = create_app(settings=prod_like_settings)

    @app.get("/_test/crash")
    async def _raise_unexpected() -> None:
        raise RuntimeError("sensitive internal detail")

    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://testserver",
    ) as client:
        response = await client.get("/_test/crash", headers={"X-Request-ID": "req-crash-500"})

    assert response.status_code == 500
    assert response.headers["X-Request-ID"] == "req-crash-500"
    body = response.json()
    assert body == {
        "error": {
            "code": "INTERNAL_SERVER_ERROR",
            "message": "An unexpected internal error occurred.",
            "details": None,
            "request_id": "req-crash-500",
        }
    }
    assert "sensitive internal detail" not in response.text


@pytest.mark.unit
def test_audit_log_model_truncates_request_id_and_normalizes_invalid_ip() -> None:
    from uuid import uuid4

    from app.modules.audit.models import AuditLogModel

    entry = AuditLogModel(
        id=uuid4(),
        action="TEST_AUDIT",
        entity_type="order",
        entity_id=uuid4(),
        ip_address="testclient",
        request_id="x" * 128,
    )
    assert entry.ip_address is None
    assert entry.request_id == "x" * 64

    ipv4_entry = AuditLogModel(
        id=uuid4(),
        action="TEST_AUDIT",
        entity_type="order",
        entity_id=uuid4(),
        ip_address=" 203.0.113.5 ",
        request_id="req-ok",
    )
    assert ipv4_entry.ip_address == "203.0.113.5"
    assert ipv4_entry.request_id == "req-ok"


@pytest.mark.api
async def test_request_validation_error_maps_to_standard_error_envelope_with_field_message(
    test_settings: Settings,
) -> None:
    from app.modules.auth.schemas import RegisterRequest

    app: FastAPI = create_app(settings=test_settings)

    @app.post("/_test/register-schema")
    async def _validate_register(payload: RegisterRequest) -> dict[str, str]:
        return {"email": payload.email}

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        response = await client.post(
            "/_test/register-schema",
            json={
                "email": "alice@example.ie",
                "password": "short",
                "first_name": "Alice",
                "last_name": "Murphy",
                "phone": "abcde",
            },
            headers={"X-Request-ID": "req-reg-422"},
        )

    assert response.status_code == 422
    assert response.headers["X-Request-ID"] == "req-reg-422"
    body = response.json()
    assert "error" in body
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert body["error"]["request_id"] == "req-reg-422"
    assert body["error"]["message"] != "Request validation failed."
    msg_lower = body["error"]["message"].lower()
    assert "password" in msg_lower or "10 characters" in msg_lower
    assert isinstance(body["error"]["details"], list)
    assert len(body["error"]["details"]) >= 2
