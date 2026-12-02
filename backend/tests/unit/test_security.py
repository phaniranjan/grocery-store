from datetime import UTC, datetime, timedelta

import pytest
from app.config import Settings
from app.core.exceptions import AuthenticationError
from app.core.security import (
    PasswordHasher,
    UserRole,
    create_access_token,
    decode_access_token,
    generate_opaque_token,
    hash_token_sha256,
)


@pytest.mark.unit
def test_argon2id_password_hashing_and_verification() -> None:
    hasher = PasswordHasher()
    hashed = hasher.hash_password("SuperSecurePass123!")

    assert hashed.startswith("$argon2id$")
    assert hasher.verify_password("SuperSecurePass123!", hashed) is True
    assert hasher.verify_password("WrongPassword", hashed) is False
    assert hasher.verify_password("SuperSecurePass123!", "invalid-hash") is False


@pytest.mark.unit
def test_opaque_token_and_sha256_hashing() -> None:
    token_a = generate_opaque_token()
    token_b = generate_opaque_token()

    assert token_a != token_b
    assert len(token_a) >= 40

    digest = hash_token_sha256(token_a)
    assert len(digest) == 64
    assert digest == hash_token_sha256(token_a)
    assert digest != hash_token_sha256(token_b)


@pytest.mark.unit
def test_jwt_access_token_round_trip_and_tamper_rejection() -> None:
    settings = Settings(
        app_env="test",
        jwt_secret_key="test-secret-key-with-at-least-32-bytes",
        access_token_expire_minutes=15,
    )
    now = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)

    token = create_access_token(
        subject="user-123",
        role=UserRole.CUSTOMER,
        settings=settings,
        now=now,
    )
    payload = decode_access_token(token, settings=settings, now=now + timedelta(minutes=5))

    assert payload.sub == "user-123"
    assert payload.role == UserRole.CUSTOMER
    assert payload.jti

    with pytest.raises(AuthenticationError, match="expired"):
        decode_access_token(token, settings=settings, now=now + timedelta(minutes=16))

    wrong_settings = Settings(
        app_env="test",
        jwt_secret_key="different-secret-key-with-at-least-32-bytes",
    )
    with pytest.raises(AuthenticationError, match="Invalid"):
        decode_access_token(token, settings=wrong_settings, now=now + timedelta(minutes=1))
