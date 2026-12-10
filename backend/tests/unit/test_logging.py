import json
import logging

import pytest
from app.core.logging import (
    JsonFormatter,
    configure_logging,
    correlation_id_ctx,
    enrich_outbox_payload_with_correlation,
    operation_ctx,
    redact_sensitive_text,
    request_id_ctx,
)


@pytest.mark.unit
def test_json_formatter_emits_structured_json_with_request_id() -> None:
    configure_logging("INFO", service_name="grocery-commerce-api", environment="staging")
    formatter = JsonFormatter()
    token = request_id_ctx.set("req-12345")
    op_token = operation_ctx.set("orders.create")
    try:
        record = logging.LogRecord(
            name="app.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=10,
            msg="Order check started",
            args=(),
            exc_info=None,
        )
        payload = json.loads(formatter.format(record))
    finally:
        operation_ctx.reset(op_token)
        request_id_ctx.reset(token)

    assert payload["level"] == "INFO"
    assert payload["severity"] == "INFO"
    assert payload["service"] == "grocery-commerce-api"
    assert payload["component"] == "app.test"
    assert payload["environment"] == "staging"
    assert payload["logger"] == "app.test"
    assert payload["message"] == "Order check started"
    assert payload["request_id"] == "req-12345"
    assert payload["correlation_id"] == "req-12345"
    assert payload["operation"] == "orders.create"
    assert "timestamp" in payload


@pytest.mark.unit
def test_redact_sensitive_text_masks_dsn_credentials_and_tokens() -> None:
    raw = (
        "Failed connecting to postgresql+asyncpg://prod_user:TopSecretPass@db.internal:5432/app "
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.secret "
        "Cookie: session=abc123token "
        "email=customer@example.ie"
    )
    redacted = redact_sensitive_text(raw)

    assert "TopSecretPass" not in redacted
    assert "eyJhbGciOiJIUzI1NiJ9.secret" not in redacted
    assert "abc123token" not in redacted
    assert "customer@example.ie" not in redacted
    assert "prod_user" in redacted
    assert "***" in redacted


@pytest.mark.unit
def test_json_formatter_preserves_and_redacts_extra_fields() -> None:
    formatter = JsonFormatter()
    logger = logging.getLogger("app.test.extra")
    corr_token = correlation_id_ctx.set("corr-98765")
    try:
        record = logger.makeRecord(
            name="app.test.extra",
            level=logging.ERROR,
            fn=__file__,
            lno=45,
            msg="outbox.worker.loop_error",
            args=(),
            exc_info=None,
            extra={
                "worker_id": "worker-1",
                "consecutive_errors": 2,
                "duration_ms": 14.5,
                "outcome": "error",
                "error_code": "EXTERNAL_UNAVAILABLE",
                "error_type": "TimeoutError",
                "authorization": "Bearer secret-jwt",
                "password": "my-raw-password",
                "token": "secret-metrics-token",
                "dsn_hint": "postgresql+asyncpg://api:SuperSecret99@db:5432/app",
            },
        )
        payload = json.loads(formatter.format(record))
    finally:
        correlation_id_ctx.reset(corr_token)

    assert payload["correlation_id"] == "corr-98765"
    assert payload["request_id"] == "corr-98765"
    assert payload["worker_id"] == "worker-1"
    assert payload["consecutive_errors"] == 2
    assert payload["duration_ms"] == 14.5
    assert payload["outcome"] == "error"
    assert payload["error_code"] == "EXTERNAL_UNAVAILABLE"
    assert payload["error_type"] == "TimeoutError"
    assert payload["authorization"] == "***"
    assert payload["password"] == "***"
    assert payload["token"] == "***"
    assert "SuperSecret99" not in payload["dsn_hint"]
    assert "***" in payload["dsn_hint"]


@pytest.mark.unit
def test_enrich_outbox_payload_with_correlation_uses_active_context() -> None:
    token = correlation_id_ctx.set("corr-checkout-42")
    try:
        enriched = enrich_outbox_payload_with_correlation({"order_id": "123"})
        preserved = enrich_outbox_payload_with_correlation(
            {"order_id": "123", "correlation_id": "corr-explicit"}
        )
    finally:
        correlation_id_ctx.reset(token)

    assert enriched == {"order_id": "123", "correlation_id": "corr-checkout-42"}
    assert preserved == {"order_id": "123", "correlation_id": "corr-explicit"}


@pytest.mark.unit
def test_json_formatter_recursively_redacts_nested_lists_tuples_and_dicts() -> None:
    formatter = JsonFormatter()
    logger = logging.getLogger("app.test.nested")
    corr_token = correlation_id_ctx.set("corr-nested-123")
    try:
        record = logger.makeRecord(
            name="app.test.nested",
            level=logging.WARNING,
            fn=__file__,
            lno=135,
            msg="bff.upstream.retry",
            args=(),
            exc_info=None,
            extra={
                "headers": [
                    ("authorization", "Bearer nested-tuple-jwt"),
                    {"cookie": "session=secret-cookie-99", "x-safe": "ok"},
                ],
                "attempts": [
                    {
                        "password": "row-password",
                        "nested": [
                            {
                                "access_token": "at-secret-1",
                                "refresh_token": "rt-secret-2",
                                "secret": "s3cr3t-value",
                                "email": "customer@example.ie",
                                "count": 3,
                            },
                            (
                                "Bearer deep-tuple-token",
                                "postgresql+asyncpg://api:DbPass@db:5432/g",
                            ),
                        ],
                    }
                ],
            },
        )
        payload = json.loads(formatter.format(record))
    finally:
        correlation_id_ctx.reset(corr_token)

    assert payload["correlation_id"] == "corr-nested-123"
    assert payload["request_id"] == "corr-nested-123"
    assert payload["headers"][0] == ["authorization", "***"]
    assert payload["headers"][1] == {"cookie": "***", "x-safe": "ok"}
    nested_dict = payload["attempts"][0]["nested"][0]
    assert nested_dict["access_token"] == "***"
    assert nested_dict["refresh_token"] == "***"
    assert nested_dict["secret"] == "***"
    assert nested_dict["email"] == "***"
    assert nested_dict["count"] == 3
    deep_tuple = payload["attempts"][0]["nested"][1]
    assert "deep-tuple-token" not in deep_tuple[0]
    assert "***" in deep_tuple[0]
    assert "DbPass" not in deep_tuple[1]
    assert "***" in deep_tuple[1]
    assert "row-password" not in json.dumps(payload)
