import json
import logging
import re
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

request_id_ctx: ContextVar[str | None] = ContextVar("request_id", default=None)

_DSN_CREDENTIAL_PATTERN = re.compile(r"(postgresql(?:\+\w+)?://[^:\s]+:)([^@\s]+)(@)")


def redact_sensitive_text(text: str) -> str:
    """Mask embedded database passwords in log messages and tracebacks."""
    return _DSN_CREDENTIAL_PATTERN.sub(r"\1***\3", text)


_STANDARD_LOG_RECORD_FIELDS = frozenset(
    logging.LogRecord("", 0, "", 0, "", (), None).__dict__.keys() | {"message", "asctime"}
)


class JsonFormatter(logging.Formatter):
    """Structured JSON log formatter with request_id correlation and DSN redaction."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_sensitive_text(record.getMessage()),
            "request_id": request_id_ctx.get(),
        }
        for key, value in record.__dict__.items():
            if key in _STANDARD_LOG_RECORD_FIELDS or key in payload or key.startswith("_"):
                continue
            payload[key] = redact_sensitive_text(value) if isinstance(value, str) else value
        if record.exc_info:
            payload["exc_info"] = redact_sensitive_text(self.formatException(record.exc_info))
        return json.dumps(payload, default=str)


class _StructuredLogHandler(logging.StreamHandler[Any]):
    """Marker stream handler so repeated configure_logging calls stay idempotent."""


def configure_logging(level: str = "INFO") -> None:
    """Configure root structured JSON logging for the backend service."""
    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    for existing in list(root_logger.handlers):
        if isinstance(existing, _StructuredLogHandler):
            root_logger.removeHandler(existing)
    handler = _StructuredLogHandler()
    handler.setFormatter(JsonFormatter())
    root_logger.addHandler(handler)
