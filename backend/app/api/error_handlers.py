from fastapi import FastAPI, Request, status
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


def register_exception_handlers(app: FastAPI) -> None:
    """Map framework-independent domain exceptions to standard API error envelopes."""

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
