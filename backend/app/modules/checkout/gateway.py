from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from app.core.exceptions import ExternalServiceUnavailableError
from app.modules.payments.models import PaymentStatus


@dataclass(frozen=True)
class PaymentInitiationResult:
    """Result returned by PaymentInitiationGateway after Phase B initiation."""

    payment_intent_id: str
    client_secret: str
    payment_status: PaymentStatus


class PaymentInitiationGateway(Protocol):
    """Port abstracting Phase B payment intent initiation outside database locks."""

    async def initiate_payment(
        self,
        *,
        order_id: UUID,
        order_number: str,
        amount_eur: Decimal,
        amount_cents: int,
        currency: str,
        idempotency_key: str,
    ) -> PaymentInitiationResult: ...


class DeferredPaymentGateway:
    """Local/test deterministic gateway placeholder before Stripe Task 1.11 integration.

    In `local` and `test` environments, creates a deterministic pending PaymentIntent token
    derived from the checkout `idempotency_key` (`pi_create_{order_id}`) so `Tx1 -> Phase B -> Tx2`
    transaction boundaries can be exercised end-to-end. In `staging` and `production`, fails
    closed with `PAYMENT_STATUS_UNCERTAIN` so real Stripe wiring is mandatory before go-live.
    """

    def __init__(self, *, app_env: str) -> None:
        self._app_env = app_env

    async def initiate_payment(
        self,
        *,
        order_id: UUID,
        order_number: str,
        amount_eur: Decimal,
        amount_cents: int,
        currency: str,
        idempotency_key: str,
    ) -> PaymentInitiationResult:
        _ = (order_number, amount_eur, amount_cents, currency)
        if self._app_env not in ("local", "test"):
            raise ExternalServiceUnavailableError(
                "Payment gateway integration is not configured for this environment.",
                code="PAYMENT_STATUS_UNCERTAIN",
                details=[{"order_id": str(order_id)}],
            )
        suffix = idempotency_key.removeprefix("pi_create_")
        intent_id = f"pi_pending_{suffix}"
        return PaymentInitiationResult(
            payment_intent_id=intent_id,
            client_secret=f"{intent_id}_secret_local",
            payment_status=PaymentStatus.REQUIRES_PAYMENT,
        )
