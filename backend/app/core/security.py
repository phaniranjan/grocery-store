import hashlib
import math
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from uuid import uuid4

import jwt
from argon2 import PasswordHasher as Argon2PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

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
    iat: datetime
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
        except (VerifyMismatchError, VerificationError, InvalidHashError, ValueError):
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


def _parse_numeric_timestamp(raw_value: object, *, claim_name: str) -> datetime:
    if (
        isinstance(raw_value, bool)
        or not isinstance(raw_value, int | float)
        or not math.isfinite(raw_value)
    ):
        raise AuthenticationError(f"Malformed '{claim_name}' claim in access token.")
    try:
        return datetime.fromtimestamp(raw_value, tz=UTC)
    except (OverflowError, OSError, ValueError) as exc:
        raise AuthenticationError(f"Malformed '{claim_name}' claim in access token.") from exc


def decode_access_token(
    token: str,
    *,
    settings: Settings,
    now: datetime | None = None,
) -> AccessTokenPayload:
    """Decode and validate a JWT access token, enforcing signature and all required claims."""
    try:
        decoded = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
            options={
                "verify_signature": True,
                "verify_exp": False,
                "verify_iat": False,
                "require": ["sub", "jti", "iat", "exp", "type", "role"],
            },
        )
    except jwt.PyJWTError as exc:
        raise AuthenticationError("Invalid access token.") from exc

    if decoded.get("type") != "access":
        raise AuthenticationError("Invalid access token type.")

    sub_raw = decoded.get("sub")
    if not isinstance(sub_raw, str) or not sub_raw.strip():
        raise AuthenticationError("Access token subject must be a non-empty string.")

    jti_raw = decoded.get("jti")
    if not isinstance(jti_raw, str) or not jti_raw.strip():
        raise AuthenticationError("Access token JTI must be a non-empty string.")

    iat_dt = _parse_numeric_timestamp(decoded.get("iat"), claim_name="iat")
    exp_dt = _parse_numeric_timestamp(decoded.get("exp"), claim_name="exp")

    if exp_dt <= iat_dt:
        raise AuthenticationError("Access token expiration must be after issued-at time.")

    check_now = now or datetime.now(UTC)
    if iat_dt > check_now:
        raise AuthenticationError("Access token cannot be issued in the future.")
    if check_now >= exp_dt:
        raise AuthenticationError("Access token has expired.")

    role_raw = decoded.get("role")
    if not isinstance(role_raw, str):
        raise AuthenticationError("Invalid access token role.")
    try:
        role = UserRole(role_raw)
    except ValueError as exc:
        raise AuthenticationError("Invalid access token role.") from exc

    return AccessTokenPayload(
        sub=sub_raw,
        role=role,
        jti=jti_raw,
        iat=iat_dt,
        exp=exp_dt,
    )
