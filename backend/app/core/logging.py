import json
import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

request_id_ctx: ContextVar[str | None] = ContextVar("request_id", default=None)
correlation_id_ctx: ContextVar[str | None] = ContextVar("correlation_id", default=None)
operation_ctx: ContextVar[str | None] = ContextVar("operation", default=None)

_SAFE_CORRELATION_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_DSN_CREDENTIAL_PATTERN = re.compile(r"(postgresql(?:\+\w+)?://[^:\s]+:)([^@\s]+)(@)")
_BEARER_TOKEN_PATTERN = re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+")
_KV_SECRET_PATTERN = re.compile(
    r"(?i)\b(password|passwd|secret|token|api_key|apikey|access_token|refresh_token|"
    r"metrics_auth_token|session|cookie)\s*([=:])\s*([^\s,;\"'&]+)"
)
_EMAIL_PATTERN = re.compile(r"\b[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")

_SENSITIVE_EXTRA_KEYS = frozenset(
    {
        "authorization",
        "cookie",
        "set_cookie",
        "set-cookie",
        "password",
        "passwd",
        "secret",
        "secret_key",
        "token",
        "access_token",
        "refresh_token",
        "api_key",
        "apikey",
        "metrics_auth_token",
        "email",
        "to_email",
        "client_secret",
        "webhook_secret",
    }
)

_SERVICE_NAME = "grocery-commerce-api"
_ENVIRONMENT = "local"


def is_safe_correlation_id(value: str | None) -> bool:
    """Return True if value matches the safe bounded correlation ID format."""
    return value is not None and bool(_SAFE_CORRELATION_ID_PATTERN.fullmatch(value))


def get_active_correlation_id() -> str | None:
    """Return current async-context correlation_id (falling back to request_id)."""
    return correlation_id_ctx.get() or request_id_ctx.get()


@contextmanager
def bind_correlation_context(
    correlation_id: str | None,
    *,
    operation: str | None = None,
) -> Iterator[None]:
    """Temporarily bind correlation_id, request_id, and optional operation ContextVars."""
    corr_token = correlation_id_ctx.set(correlation_id)
    req_token = request_id_ctx.set(correlation_id)
    op_token = operation_ctx.set(operation) if operation is not None else None
    try:
        yield
    finally:
        if op_token is not None:
            operation_ctx.reset(op_token)
        request_id_ctx.reset(req_token)
        correlation_id_ctx.reset(corr_token)


def enrich_outbox_payload_with_correlation(payload: dict[str, Any]) -> dict[str, Any]:
    """Attach the active correlation_id to an outbox payload when absent."""
    active_corr = get_active_correlation_id()
    if not active_corr or not isinstance(payload, dict):
        return payload
    existing = payload.get("correlation_id")
    if isinstance(existing, str) and is_safe_correlation_id(existing):
        return payload
    return {**payload, "correlation_id": active_corr}


def redact_sensitive_text(text: str) -> str:
    """Mask embedded DSN passwords, auth tokens, secrets, cookies, and emails."""
    cleaned = _DSN_CREDENTIAL_PATTERN.sub(r"\1***\3", text)
    cleaned = _BEARER_TOKEN_PATTERN.sub(r"\1 ***", cleaned)
    cleaned = _KV_SECRET_PATTERN.sub(r"\1\2***", cleaned)
    cleaned = _EMAIL_PATTERN.sub(r"***@\1", cleaned)
    return cleaned


def _sanitize_extra_value(key: str, value: Any) -> Any:
    """Recursively sanitize extra log values across strings, dicts, lists, and tuples."""
    if key and key.lower() in _SENSITIVE_EXTRA_KEYS:
        return "***"
    if isinstance(value, str):
        return redact_sensitive_text(value)
    if isinstance(value, dict):
        return {str(k): _sanitize_extra_value(str(k), v) for k, v in value.items()}
    if isinstance(value, tuple):
        if (
            len(value) == 2
            and isinstance(value[0], str)
            and value[0].lower() in _SENSITIVE_EXTRA_KEYS
        ):
            return (value[0], "***")
        return tuple(_sanitize_extra_value("", item) for item in value)
    if isinstance(value, list):
        return [_sanitize_extra_value("", item) for item in value]
    return value


_STANDARD_LOG_RECORD_FIELDS = frozenset(
    logging.LogRecord("", 0, "", 0, "", (), None).__dict__.keys() | {"message", "asctime"}
)


class JsonFormatter(logging.Formatter):
    """Structured JSON log formatter with correlation IDs and sensitive-data scrubbing."""

    def format(self, record: logging.LogRecord) -> str:
        active_corr = correlation_id_ctx.get() or request_id_ctx.get()
        active_req = request_id_ctx.get() or correlation_id_ctx.get()
        active_op = record.__dict__.get("operation") or operation_ctx.get()
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "severity": record.levelname,
            "service": _SERVICE_NAME,
            "component": record.name,
            "environment": _ENVIRONMENT,
            "logger": record.name,
            "message": redact_sensitive_text(record.getMessage()),
            "correlation_id": active_corr,
            "request_id": active_req,
        }
        if active_op is not None:
            payload["operation"] = _sanitize_extra_value("operation", active_op)
        for key, value in record.__dict__.items():
            if key in _STANDARD_LOG_RECORD_FIELDS or key in payload or key.startswith("_"):
                continue
            payload[key] = _sanitize_extra_value(key, value)
        if record.exc_info:
            payload["exc_info"] = redact_sensitive_text(self.formatException(record.exc_info))
        return json.dumps(payload, default=str)


class _StructuredLogHandler(logging.StreamHandler[Any]):
    """Marker stream handler so repeated configure_logging calls stay idempotent."""


def configure_logging(
    level: str = "INFO",
    *,
    service_name: str | None = None,
    environment: str | None = None,
) -> None:
    """Configure root structured JSON logging for the backend service or worker."""
    global _SERVICE_NAME, _ENVIRONMENT
    if service_name:
        _SERVICE_NAME = service_name
    if environment:
        _ENVIRONMENT = environment

    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    for existing in list(root_logger.handlers):
        if isinstance(existing, _StructuredLogHandler):
            root_logger.removeHandler(existing)
    handler = _StructuredLogHandler()
    handler.setFormatter(JsonFormatter())
    root_logger.addHandler(handler)
