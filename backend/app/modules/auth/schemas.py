import re
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field

from app.core.security import UserRole
from app.modules.customers.models import SubstitutionPreference
from app.modules.customers.phone import normalize_and_validate_phone

_EMAIL_PATTERN = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")


def _normalize_email(value: str) -> str:
    normalized = value.strip().lower()
    if len(normalized) > 320 or not _EMAIL_PATTERN.fullmatch(normalized):
        raise ValueError("Invalid email address format.")
    return normalized


def _normalize_non_empty_text(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError("Value cannot be blank.")
    return stripped


NormalizedEmail = Annotated[
    str,
    Field(max_length=320, json_schema_extra={"format": "email"}),
    AfterValidator(_normalize_email),
]
NonEmptyName = Annotated[str, BeforeValidator(_normalize_non_empty_text)]
NormalizedPhone = Annotated[str, BeforeValidator(normalize_and_validate_phone)]


class RegisterRequest(BaseModel):
    """Customer registration payload."""

    email: NormalizedEmail
    password: str = Field(min_length=10, max_length=128)
    first_name: NonEmptyName = Field(min_length=1, max_length=100)
    last_name: NonEmptyName = Field(min_length=1, max_length=100)
    phone: NormalizedPhone
    marketing_opt_in: bool = False
    default_substitution_pref: SubstitutionPreference = SubstitutionPreference.ALLOW_SIMILAR


class LoginRequest(BaseModel):
    """User login credentials payload."""

    email: NormalizedEmail
    password: str = Field(min_length=1, max_length=128)


class RefreshRequest(BaseModel):
    """Refresh token rotation payload."""

    refresh_token: NonEmptyName = Field(min_length=1, max_length=512)


class LogoutRequest(BaseModel):
    """Optional logout payload identifying the session refresh token family to revoke."""

    refresh_token: NonEmptyName | None = Field(default=None, min_length=1, max_length=512)


class PasswordResetRequest(BaseModel):
    """Public password-reset request payload."""

    email: NormalizedEmail


class PasswordResetConfirmRequest(BaseModel):
    """Single-use password-reset confirmation payload."""

    token: NonEmptyName = Field(min_length=1, max_length=512)
    new_password: str = Field(min_length=10, max_length=128)


class PasswordResetResponse(BaseModel):
    """Generic password-reset response preserving email-enumeration safety."""

    message: str


class AuthenticatedUserResponse(BaseModel):
    """Public representation of an authenticated user (never exposes password hash)."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str
    role: UserRole
    is_active: bool
    email_verified_at: datetime | None
    created_at: datetime


class AuthTokenResponse(BaseModel):
    """Access + refresh token bundle returned on registration and login."""

    access_token: str
    refresh_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    user: AuthenticatedUserResponse
