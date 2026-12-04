import hashlib
import hmac
import time

from app.core.exceptions import AuthenticationError, ExternalServiceUnavailableError


def verify_stripe_signature(
    *,
    raw_body: bytes,
    signature_header: str | None,
    webhook_secret: str,
    tolerance_seconds: int = 300,
    now_epoch: int | None = None,
) -> None:
    """Verify a Stripe `Stripe-Signature` v1 HMAC-SHA256 header over exact raw request bytes."""
    if not webhook_secret:
        raise ExternalServiceUnavailableError(
            "Stripe webhook signing secret is not configured.",
            code="WEBHOOK_UNCONFIGURED",
        )

    if not signature_header or not signature_header.strip():
        raise AuthenticationError(
            "Missing Stripe-Signature header.",
            code="INVALID_STRIPE_SIGNATURE",
        )

    timestamp: int | None = None
    v1_signatures: list[str] = []
    for part in signature_header.split(","):
        key, sep, value = part.strip().partition("=")
        if not sep:
            continue
        if key == "t":
            try:
                timestamp = int(value)
            except ValueError:
                timestamp = None
                break
        elif key == "v1" and value:
            v1_signatures.append(value.lower())

    if timestamp is None or not v1_signatures:
        raise AuthenticationError(
            "Malformed Stripe-Signature header.",
            code="INVALID_STRIPE_SIGNATURE",
        )

    current_epoch = int(time.time()) if now_epoch is None else now_epoch
    if tolerance_seconds >= 0 and abs(current_epoch - timestamp) > tolerance_seconds:
        raise AuthenticationError(
            "Stripe webhook timestamp is outside the allowed tolerance window.",
            code="INVALID_STRIPE_SIGNATURE",
        )

    signed_payload = f"{timestamp}.".encode() + raw_body
    expected_sig = hmac.new(
        webhook_secret.encode("utf-8"),
        signed_payload,
        hashlib.sha256,
    ).hexdigest()

    if not any(hmac.compare_digest(expected_sig, candidate) for candidate in v1_signatures):
        raise AuthenticationError(
            "Invalid Stripe webhook signature.",
            code="INVALID_STRIPE_SIGNATURE",
        )
