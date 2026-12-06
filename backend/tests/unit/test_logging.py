import json
import logging

import pytest
from app.core.logging import JsonFormatter, redact_sensitive_text, request_id_ctx


@pytest.mark.unit
def test_json_formatter_emits_structured_json_with_request_id() -> None:
    formatter = JsonFormatter()
    token = request_id_ctx.set("req-12345")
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
        request_id_ctx.reset(token)

    assert payload["level"] == "INFO"
    assert payload["logger"] == "app.test"
    assert payload["message"] == "Order check started"
    assert payload["request_id"] == "req-12345"
    assert "timestamp" in payload


@pytest.mark.unit
def test_redact_sensitive_text_masks_dsn_credentials_and_tokens() -> None:
    raw = "Failed connecting to postgresql+asyncpg://prod_user:TopSecretPass@db.internal:5432/app"
    redacted = redact_sensitive_text(raw)

    assert "TopSecretPass" not in redacted
    assert "prod_user" in redacted
    assert "***" in redacted


@pytest.mark.unit
def test_json_formatter_preserves_and_redacts_extra_fields() -> None:
    formatter = JsonFormatter()
    logger = logging.getLogger("app.test.extra")
    record = logger.makeRecord(
        name="app.test.extra",
        level=logging.INFO,
        fn=__file__,
        lno=45,
        msg="outbox.worker.loop_error",
        args=(),
        exc_info=None,
        extra={
            "worker_id": "worker-1",
            "consecutive_errors": 2,
            "dsn_hint": "postgresql+asyncpg://api:SuperSecret99@db:5432/app",
        },
    )
    payload = json.loads(formatter.format(record))

    assert payload["worker_id"] == "worker-1"
    assert payload["consecutive_errors"] == 2
    assert "SuperSecret99" not in payload["dsn_hint"]
    assert "***" in payload["dsn_hint"]
