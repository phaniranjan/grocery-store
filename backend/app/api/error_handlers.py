import logging
from collections.abc import Sequence
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.core.exceptions import (
    AuthenticationError,
    ConflictError,
    DomainException,
    ExternalServiceUnavailableError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitExceededError,
    ValidationDomainError,
)
from app.core.logging import request_id_ctx

logger = logging.getLogger(__name__)

_STATUS_MAP: tuple[tuple[type[DomainException], int], ...] = (
    (AuthenticationError, status.HTTP_401_UNAUTHORIZED),
    (PermissionDeniedError, status.HTTP_403_FORBIDDEN),
    (NotFoundError, status.HTTP_404_NOT_FOUND),
    (ConflictError, status.HTTP_409_CONFLICT),
    (ValidationDomainError, status.HTTP_422_UNPROCESSABLE_CONTENT),
    (RateLimitExceededError, status.HTTP_429_TOO_MANY_REQUESTS),
    (ExternalServiceUnavailableError, status.HTTP_503_SERVICE_UNAVAILABLE),
)


def _resolve_status_code(exc: DomainException) -> int:
    for exc_type, http_status in _STATUS_MAP:
        if isinstance(exc, exc_type):
            return http_status
    return status.HTTP_400_BAD_REQUEST


def _format_validation_summary(
    errors: Sequence[Any],
) -> tuple[str, list[dict[str, str]]]:
    details: list[dict[str, str]] = []
    messages: list[str] = []
    for err in errors:
        raw_loc = err.get("loc") if isinstance(err, dict) else None
        loc_parts = (
            [str(part) for part in raw_loc if part not in ("body", "query", "path")]
            if isinstance(raw_loc, (list, tuple))
            else []
        )
        field_key = ".".join(loc_parts) if loc_parts else "request"
        raw_msg = str(err.get("msg", "Invalid value.")).removeprefix("Value error, ").strip()
        err_type = str(err.get("type", "value_error"))
        details.append({"field": field_key, "message": raw_msg, "type": err_type})
        if len(messages) < 3:
            if loc_parts:
                friendly = loc_parts[-1].replace("_", " ")
                if friendly.lower() in raw_msg.lower():
                    messages.append(raw_msg)
                else:
                    messages.append(f"{friendly}: {raw_msg}")
            else:
                messages.append(raw_msg)

    summary = "; ".join(messages) if messages else "Request validation failed."
    return summary, details


def register_exception_handlers(app: FastAPI) -> None:
    """Map framework-independent domain exceptions to standard API error envelopes."""

    @app.exception_handler(RequestValidationError)
    async def request_validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None) or request_id_ctx.get() or ""
        summary, details = _format_validation_summary(list(exc.errors()))
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            headers={"X-Request-ID": request_id} if request_id else None,
            content={
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": summary,
                    "details": details,
                    "request_id": request_id,
                }
            },
        )

    @app.exception_handler(DomainException)
    async def domain_exception_handler(request: Request, exc: DomainException) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None) or request_id_ctx.get() or ""
        return JSONResponse(
            status_code=_resolve_status_code(exc),
            content={
                "error": {
                    "code": exc.code,
                    "message": exc.message,
                    "details": exc.details,
                    "request_id": request_id,
                }
            },
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None) or request_id_ctx.get() or ""
        logger.exception(
            "api.unhandled_exception",
            extra={
                "method": request.method,
                "path": request.url.path,
                "exception_type": type(exc).__name__,
            },
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            headers={"X-Request-ID": request_id} if request_id else None,
            content={
                "error": {
                    "code": "INTERNAL_SERVER_ERROR",
                    "message": "An unexpected internal error occurred.",
                    "details": None,
                    "request_id": request_id,
                }
            },
        )
