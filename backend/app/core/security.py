import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from uuid import uuid4

import jwt
from argon2 import PasswordHasher as Argon2PasswordHasher
from argon2.exceptions import VerifyMismatchError

from app.config import Settings
from app.core.exceptions import AuthenticationError


class UserRole(StrEnum):
    """Role-based access control levels defined in the platform architecture."""

    CUSTOMER = "CUSTOMER"
    PICKER_STAFF = "PICKER_STAFF"
    STORE_MANAGER = "STORE_MANAGER"
    ADMIN = "ADMIN"


@dataclass(frozen=True, slots=True)
class AccessTokenPayload:
    """Validated claims extracted from a JWT access token."""

    sub: str
    role: UserRole
    jti: str
    exp: datetime


class PasswordHasher:
    """Argon2id password hashing and verification wrapper."""

    def __init__(self) -> None:
        self._hasher = Argon2PasswordHasher()

    def hash_password(self, plain_password: str) -> str:
        """Hash a plaintext password using Argon2id."""
        return self._hasher.hash(plain_password)

    def verify_password(self, plain_password: str, password_hash: str) -> bool:
        """Verify a plaintext password against a stored Argon2id hash."""
        try:
            return self._hasher.verify(password_hash, plain_password)
        except (VerifyMismatchError, ValueError):
            return False

    def needs_rehash(self, password_hash: str) -> bool:
        """Return True if the stored hash uses outdated Argon2 parameters."""
        return self._hasher.check_needs_rehash(password_hash)


def generate_opaque_token(nbytes: int = 32) -> str:
    """Generate a URL-safe cryptographically random opaque token (256 bits default)."""
    return secrets.token_urlsafe(nbytes)


def hash_token_sha256(raw_token: str) -> str:
    """Return a 64-character lowercase SHA-256 hex digest for persisted token storage."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def create_access_token(
    *,
    subject: str,
    role: UserRole,
    settings: Settings,
    expires_delta: timedelta | None = None,
    now: datetime | None = None,
) -> str:
    """Issue a signed JWT access token."""
    issued_at = now or datetime.now(UTC)
    ttl = expires_delta or timedelta(minutes=settings.access_token_expire_minutes)
    expires_at = issued_at + ttl

    claims = {
        "sub": subject,
        "role": role.value,
        "type": "access",
        "jti": str(uuid4()),
        "iat": int(issued_at.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    return jwt.encode(claims, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def decode_access_token(
    token: str,
    *,
    settings: Settings,
    now: datetime | None = None,
) -> AccessTokenPayload:
    """Decode and validate a JWT access token, checking expiry against optional test time."""
    try:
        decoded = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
            options={"verify_exp": False},
        )
    except jwt.PyJWTError as exc:
        raise AuthenticationError("Invalid access token.") from exc

    if decoded.get("type") != "access":
        raise AuthenticationError("Invalid access token type.")

    exp_raw = decoded.get("exp")
    sub_raw = decoded.get("sub")
    role_raw = decoded.get("role")
    jti_raw = decoded.get("jti")

    if not isinstance(exp_raw, int | float) or not isinstance(sub_raw, str):
        raise AuthenticationError("Invalid access token claims.")

    exp_dt = datetime.fromtimestamp(exp_raw, tz=UTC)
    check_now = now or datetime.now(UTC)
    if check_now >= exp_dt:
        raise AuthenticationError("Access token has expired.")

    try:
        role = UserRole(str(role_raw))
    except ValueError as exc:
        raise AuthenticationError("Invalid access token role.") from exc

    return AccessTokenPayload(
        sub=sub_raw,
        role=role,
        jti=str(jti_raw or ""),
        exp=exp_dt,
    )
