from fastapi import Request

from app.config import Settings, get_settings
from app.core.security import PasswordHasher
from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.auth.service import AuthService

_PASSWORD_HASHER = PasswordHasher()


def get_auth_service(request: Request) -> AuthService:
    """Build AuthService backed by the application's async session factory and settings."""
    session_factory = request.app.state.session_factory
    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    return AuthService(
        uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
        settings=settings,
        password_hasher=_PASSWORD_HASHER,
    )
