from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import Settings, get_settings
from app.core.exceptions import AuthenticationError
from app.core.security import PasswordHasher, decode_access_token
from app.core.uow import SqlAlchemyUnitOfWork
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
