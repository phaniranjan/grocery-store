from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from app.config import Settings
from app.core.exceptions import AuthenticationError
from app.core.security import (
    PasswordHasher,
    UserRole,
    create_access_token,
    decode_access_token,
    decrypt_outbox_secret,
    encrypt_outbox_secret,
    generate_opaque_token,
    hash_token_sha256,
)


def _encode_raw(claims: dict[str, Any], settings: Settings) -> str:
    return jwt.encode(claims, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


@pytest.mark.unit
def test_argon2id_password_hashing_and_verification() -> None:
    hasher = PasswordHasher()
    hashed = hasher.hash_password("SuperSecurePass123!")

    assert hashed.startswith("$argon2id$")
    assert hasher.verify_password("SuperSecurePass123!", hashed) is True
    assert hasher.verify_password("WrongPassword", hashed) is False
    assert hasher.verify_password("SuperSecurePass123!", "invalid-hash") is False
    assert hasher.verify_password("SuperSecurePass123!", "$argon2id$v=19$m=65536$bad") is False
    assert hasher.verify_password("SuperSecurePass123!", "") is False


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
    assert payload.iat == now
    assert payload.exp == now + timedelta(minutes=15)

    with pytest.raises(AuthenticationError, match="expired"):
        decode_access_token(token, settings=settings, now=now + timedelta(minutes=16))

    wrong_settings = Settings(
        app_env="test",
        jwt_secret_key="different-secret-key-with-at-least-32-bytes",
    )
    with pytest.raises(AuthenticationError, match="Invalid"):
        decode_access_token(token, settings=wrong_settings, now=now + timedelta(minutes=1))


@pytest.mark.unit
@pytest.mark.parametrize("missing_claim", ["sub", "jti", "iat", "exp", "type", "role"])
def test_jwt_rejects_missing_required_claims(missing_claim: str) -> None:
    settings = Settings(
        app_env="test",
        jwt_secret_key="test-secret-key-with-at-least-32-bytes",
    )
    now = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
    claims: dict[str, Any] = {
        "sub": "user-123",
        "role": UserRole.CUSTOMER.value,
        "type": "access",
        "jti": "jti-123",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=15)).timestamp()),
    }
    del claims[missing_claim]

    token = _encode_raw(claims, settings)
    with pytest.raises(AuthenticationError):
        decode_access_token(token, settings=settings, now=now + timedelta(minutes=1))


@pytest.mark.unit
def test_jwt_rejects_empty_subject_or_jti_and_bad_types() -> None:
    settings = Settings(
        app_env="test",
        jwt_secret_key="test-secret-key-with-at-least-32-bytes",
    )
    now = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
    base: dict[str, Any] = {
        "sub": "user-123",
        "role": UserRole.CUSTOMER.value,
        "type": "access",
        "jti": "jti-123",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=15)).timestamp()),
    }

    for field, bad_val in [
        ("sub", ""),
        ("sub", "   "),
        ("jti", ""),
        ("jti", "   "),
        ("exp", "not-a-timestamp"),
        ("exp", True),
        ("iat", "not-a-timestamp"),
        ("iat", False),
        ("type", "refresh"),
        ("role", "SUPERUSER"),
    ]:
        mutated = {**base, field: bad_val}
        token = _encode_raw(mutated, settings)
        with pytest.raises(AuthenticationError):
            decode_access_token(token, settings=settings, now=now + timedelta(minutes=1))


@pytest.mark.unit
def test_jwt_rejects_future_issued_and_exp_not_after_iat() -> None:
    settings = Settings(
        app_env="test",
        jwt_secret_key="test-secret-key-with-at-least-32-bytes",
    )
    now = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)

    future_token = _encode_raw(
        {
            "sub": "user-123",
            "role": UserRole.CUSTOMER.value,
            "type": "access",
            "jti": "jti-future",
            "iat": int((now + timedelta(minutes=5)).timestamp()),
            "exp": int((now + timedelta(minutes=20)).timestamp()),
        },
        settings,
    )
    with pytest.raises(AuthenticationError, match="future"):
        decode_access_token(future_token, settings=settings, now=now)

    non_increasing_token = _encode_raw(
        {
            "sub": "user-123",
            "role": UserRole.CUSTOMER.value,
            "type": "access",
            "jti": "jti-equal",
            "iat": int(now.timestamp()),
            "exp": int(now.timestamp()),
        },
        settings,
    )
    with pytest.raises(AuthenticationError, match="after issued-at"):
        decode_access_token(non_increasing_token, settings=settings, now=now)


@pytest.mark.unit
def test_outbox_secret_encryption_round_trip_and_tamper_rejection() -> None:
    key = "test-outbox-encryption-secret-key-32bytes"
    token = "raw-reset-bearer-token-secret"

    enc1 = encrypt_outbox_secret(token, key=key, associated_data="password_reset:u1")
    enc2 = encrypt_outbox_secret(token, key=key, associated_data="password_reset:u1")

    assert enc1.startswith("v1:")
    assert enc1 != enc2
    assert token not in enc1
    assert decrypt_outbox_secret(enc1, key=key, associated_data="password_reset:u1") == token

    with pytest.raises(AuthenticationError):
        decrypt_outbox_secret(
            enc1,
            key="wrong-outbox-encryption-secret-key-32",
            associated_data="password_reset:u1",
        )

    with pytest.raises(AuthenticationError):
        decrypt_outbox_secret(enc1, key=key, associated_data="password_reset:u2")

    tampered = f"{enc1[:-2]}AA"
    with pytest.raises(AuthenticationError):
        decrypt_outbox_secret(tampered, key=key, associated_data="password_reset:u1")
