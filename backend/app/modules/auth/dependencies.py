from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import Settings, get_settings
from app.core.exceptions import AuthenticationError, PermissionDeniedError
from app.core.security import PasswordHasher, UserRole, decode_access_token
from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.auth.rate_limiter import PostgresSlidingWindowRateLimiter, RateLimiter
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.auth.service import AuthService

_PASSWORD_HASHER = PasswordHasher()
_BEARER_SCHEME = HTTPBearer(auto_error=False)


def get_auth_settings(request: Request) -> Settings:
    """Resolve runtime settings stored on the FastAPI app state."""
    app_settings: Settings | None = getattr(request.app.state, "settings", None)
    return app_settings or get_settings()


def get_auth_service(request: Request) -> AuthService:
    """Build AuthService backed by the application's async session factory and settings."""
    session_factory = request.app.state.session_factory
    settings = get_auth_settings(request)
    return AuthService(
        uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
        settings=settings,
        password_hasher=_PASSWORD_HASHER,
    )


def _build_postgres_rate_limiter(
    request: Request,
    *,
    max_requests: int,
    window_seconds: int,
) -> RateLimiter:
    session_factory = request.app.state.session_factory
    return PostgresSlidingWindowRateLimiter(
        uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
        max_requests=max_requests,
        window_seconds=window_seconds,
    )


def get_password_reset_rate_limiter(request: Request) -> RateLimiter:
    """Build the PostgreSQL-backed sliding-window rate limiter for password-reset requests."""
    settings = get_auth_settings(request)
    return _build_postgres_rate_limiter(
        request,
        max_requests=settings.password_reset_rate_limit_requests,
        window_seconds=settings.password_reset_rate_limit_window_seconds,
    )


def get_login_rate_limiter(request: Request) -> RateLimiter:
    """Build the PostgreSQL-backed sliding-window rate limiter for login attempts."""
    settings = get_auth_settings(request)
    return _build_postgres_rate_limiter(
        request,
        max_requests=settings.login_rate_limit_requests,
        window_seconds=settings.login_rate_limit_window_seconds,
    )


async def get_current_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_BEARER_SCHEME)],
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> AuthenticatedUserResponse:
    """Validate Bearer JWT access token and return the active user."""
    if (
        credentials is None
        or credentials.scheme.lower() != "bearer"
        or not credentials.credentials.strip()
    ):
        raise AuthenticationError(
            "Authentication credentials were not provided.",
            code="MISSING_ACCESS_TOKEN",
        )

    settings = get_auth_settings(request)
    token_payload = decode_access_token(credentials.credentials, settings=settings)
    try:
        user_id = UUID(token_payload.sub)
    except ValueError as exc:
        raise AuthenticationError("Invalid access token subject.") from exc

    return await auth_service.get_authenticated_user(user_id)


def require_roles(
    *allowed_roles: UserRole,
) -> Callable[[AuthenticatedUserResponse], AuthenticatedUserResponse]:
    """Enforce role-based access control on authenticated endpoints."""
    allowed = frozenset(allowed_roles)

    def _role_guard(
        current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    ) -> AuthenticatedUserResponse:
        if current_user.role not in allowed:
            raise PermissionDeniedError(
                "You do not have permission to perform this action.",
                code="INSUFFICIENT_PERMISSIONS",
            )
        return current_user

    return _role_guard


require_picker_staff = require_roles(
    UserRole.PICKER_STAFF,
    UserRole.STORE_MANAGER,
    UserRole.ADMIN,
)
require_store_manager = require_roles(UserRole.STORE_MANAGER, UserRole.ADMIN)
require_admin = require_roles(UserRole.ADMIN)
