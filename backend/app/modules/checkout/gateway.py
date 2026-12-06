from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal, Protocol
from uuid import UUID, uuid4

import httpx

from app.core.exceptions import (
    ConflictError,
    ExternalServiceUnavailableError,
    NotFoundError,
    PaymentRejectedError,
    ValidationDomainError,
)
from app.modules.payments.models import LocalSimulatedPaymentIntentModel, PaymentStatus
from app.modules.payments.repository import (
    PaymentWebhookRepository,
    SqlAlchemyPaymentWebhookRepository,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.core.uow import UnitOfWork


def _utc_now() -> datetime:
    return datetime.now(UTC)


_TERMINAL_DEFINITIVE_REJECTION_HTTP_CODES = frozenset({400, 402})
_RETRYABLE_UNCERTAIN_HTTP_CODES = frozenset({408, 409, 429})


@dataclass(frozen=True)
class PaymentInitiationResult:
    """Result returned by PaymentInitiationGateway after Phase B initiation."""

    payment_intent_id: str
    client_secret: str
    payment_status: PaymentStatus


@dataclass(frozen=True)
class StripePaymentIntentSnapshot:
    """Authoritative PaymentIntent state retrieved from Stripe."""

    payment_intent_id: str
    status: str
    amount_cents: int
    currency: str
    client_secret: str | None = None
    order_id_metadata: str | None = None
    amount_received_cents: int | None = None
    created_at: datetime | None = None


@dataclass(frozen=True)
class StripeRefundResult:
    """Authoritative Refund state returned by Stripe."""

    stripe_refund_id: str
    status: str
    amount_cents: int


@dataclass(frozen=True)
class StripeRefundSnapshot:
    """Authoritative Refund list record retrieved from Stripe during reconciliation."""

    stripe_refund_id: str
    payment_intent_id: str | None
    status: str
    amount_cents: int
    currency: str
    created_at: datetime | None = None
    idempotency_key_metadata: str | None = None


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


class StripeOperationsGateway(PaymentInitiationGateway, Protocol):
    """Extended payment gateway port supporting Stripe retrieval, cancel, and refunds."""

    async def retrieve_payment_intent(
        self,
        *,
        payment_intent_id: str,
    ) -> StripePaymentIntentSnapshot | None: ...

    async def cancel_payment_intent(
        self,
        *,
        payment_intent_id: str,
        idempotency_key: str,
    ) -> StripePaymentIntentSnapshot: ...

    async def create_refund(
        self,
        *,
        payment_intent_id: str,
        amount_cents: int,
        reason: str,
        idempotency_key: str,
    ) -> StripeRefundResult: ...

    async def retrieve_refund(
        self,
        *,
        refund_id: str,
    ) -> StripeRefundSnapshot | None: ...

    async def find_refund_by_idempotency_key(
        self,
        *,
        payment_intent_id: str,
        idempotency_key: str,
    ) -> StripeRefundSnapshot | None: ...


class StripeReconciliationGateway(Protocol):
    """Read-only Stripe list port for daily payment and refund reconciliation."""

    async def list_payment_intents(
        self,
        *,
        created_gte: datetime,
        created_lt: datetime,
    ) -> list[StripePaymentIntentSnapshot]: ...

    async def list_refunds(
        self,
        *,
        created_gte: datetime,
        created_lt: datetime,
    ) -> list[StripeRefundSnapshot]: ...


def map_stripe_intent_status(stripe_status: str) -> PaymentStatus:
    """Map Stripe PaymentIntent lifecycle status into local PaymentStatus."""
    normalized = stripe_status.strip().lower()
    if normalized == "succeeded":
        return PaymentStatus.SUCCEEDED
    if normalized in ("processing", "requires_capture"):
        return PaymentStatus.AUTHORIZED
    if normalized == "canceled":
        return PaymentStatus.CANCELLED
    return PaymentStatus.REQUIRES_PAYMENT


def _parse_stripe_error(response: httpx.Response) -> tuple[str | None, str]:
    try:
        payload = response.json()
    except ValueError:
        return None, response.text or f"Stripe returned HTTP {response.status_code}"
    if not isinstance(payload, dict):
        return None, f"Stripe returned HTTP {response.status_code}"
    error_obj = payload.get("error")
    if isinstance(error_obj, dict):
        code = error_obj.get("code")
        msg = error_obj.get("message")
        return (
            str(code) if isinstance(code, str) else None,
            str(msg) if isinstance(msg, str) and msg else f"Stripe HTTP {response.status_code}",
        )
    return None, f"Stripe returned HTTP {response.status_code}"


def _snapshot_from_pi_payload(payload: dict[str, Any]) -> StripePaymentIntentSnapshot:
    pi_id = payload.get("id")
    pi_status = payload.get("status")
    amount = payload.get("amount")
    currency = payload.get("currency")
    if (
        not isinstance(pi_id, str)
        or not pi_id
        or not isinstance(pi_status, str)
        or not isinstance(amount, int)
        or isinstance(amount, bool)
        or not isinstance(currency, str)
    ):
        raise ExternalServiceUnavailableError(
            "Stripe returned an incomplete PaymentIntent payload.",
            code="PAYMENT_STATUS_UNCERTAIN",
        )
    metadata = payload.get("metadata")
    order_id_meta = None
    if isinstance(metadata, dict) and isinstance(metadata.get("order_id"), str):
        order_id_meta = metadata["order_id"]
    raw_received = payload.get("amount_received")
    amount_received_cents = (
        raw_received
        if isinstance(raw_received, int)
        and not isinstance(raw_received, bool)
        and raw_received >= 0
        else None
    )
    client_secret = payload.get("client_secret")
    raw_created = payload.get("created")
    created_at = (
        datetime.fromtimestamp(raw_created, tz=UTC)
        if isinstance(raw_created, int) and not isinstance(raw_created, bool) and raw_created >= 0
        else None
    )
    return StripePaymentIntentSnapshot(
        payment_intent_id=pi_id,
        status=pi_status,
        amount_cents=amount,
        currency=currency.upper(),
        client_secret=client_secret if isinstance(client_secret, str) else None,
        order_id_metadata=order_id_meta,
        amount_received_cents=amount_received_cents,
        created_at=created_at,
    )


def _snapshot_from_refund_payload(payload: dict[str, Any]) -> StripeRefundSnapshot:
    refund_id = payload.get("id")
    status_val = payload.get("status")
    amount = payload.get("amount")
    currency = payload.get("currency")
    if (
        not isinstance(refund_id, str)
        or not refund_id
        or not isinstance(status_val, str)
        or not isinstance(amount, int)
        or isinstance(amount, bool)
        or not isinstance(currency, str)
    ):
        raise ExternalServiceUnavailableError(
            "Stripe returned an incomplete Refund payload.",
            code="PAYMENT_STATUS_UNCERTAIN",
        )
    raw_pi = payload.get("payment_intent")
    pi_id = (
        raw_pi
        if isinstance(raw_pi, str)
        else (str(raw_pi["id"]) if isinstance(raw_pi, dict) and raw_pi.get("id") else None)
    )
    raw_created = payload.get("created")
    created_at = (
        datetime.fromtimestamp(raw_created, tz=UTC)
        if isinstance(raw_created, int) and not isinstance(raw_created, bool) and raw_created >= 0
        else None
    )
    metadata = payload.get("metadata")
    idem_meta = (
        metadata.get("idempotency_key")
        if isinstance(metadata, dict) and isinstance(metadata.get("idempotency_key"), str)
        else None
    )
    return StripeRefundSnapshot(
        stripe_refund_id=refund_id,
        payment_intent_id=pi_id,
        status=status_val,
        amount_cents=amount,
        currency=currency.upper(),
        created_at=created_at,
        idempotency_key_metadata=idem_meta,
    )


class StripeHttpPaymentGateway:
    """Async httpx-backed Stripe REST API gateway executing outside database locks."""

    def __init__(
        self,
        *,
        secret_key: str,
        base_url: str = "https://api.stripe.com",
        timeout_seconds: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._secret_key = secret_key
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._transport = transport
        self._http_client = http_client

    def _build_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._base_url,
            timeout=self._timeout_seconds,
            headers={"Authorization": f"Bearer {self._secret_key}"},
            transport=self._transport,
        )

    async def _request(
        self,
        method: str,
        path: str,
        *,
        data: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
        idempotency_key: str | None = None,
    ) -> httpx.Response:
        if not self._secret_key:
            raise ExternalServiceUnavailableError(
                "Stripe API key is not configured.",
                code="PAYMENT_STATUS_UNCERTAIN",
            )
        headers: dict[str, str] = {}
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        try:
            if self._http_client is not None:
                return await self._http_client.request(
                    method,
                    f"{self._base_url}{path}",
                    data=data,
                    params=params,
                    headers={"Authorization": f"Bearer {self._secret_key}", **headers},
                )
            async with self._build_client() as client:
                return await client.request(method, path, data=data, params=params, headers=headers)
        except (httpx.TimeoutException, httpx.TransportError, OSError) as exc:
            raise ExternalServiceUnavailableError(
                "Unable to confirm payment status with Stripe.",
                code="PAYMENT_STATUS_UNCERTAIN",
            ) from exc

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
        _ = amount_eur
        response = await self._request(
            "POST",
            "/v1/payment_intents",
            idempotency_key=idempotency_key,
            data={
                "amount": str(amount_cents),
                "currency": currency.lower(),
                "automatic_payment_methods[enabled]": "true",
                "metadata[order_id]": str(order_id),
                "metadata[order_number]": order_number,
            },
        )
        if response.status_code == 200:
            try:
                payload = response.json()
            except ValueError as exc:
                raise ExternalServiceUnavailableError(
                    "Invalid JSON response from Stripe PaymentIntent creation.",
                    code="PAYMENT_STATUS_UNCERTAIN",
                ) from exc
            if not isinstance(payload, dict):
                raise ExternalServiceUnavailableError(
                    "Unexpected Stripe PaymentIntent response structure.",
                    code="PAYMENT_STATUS_UNCERTAIN",
                )
            snapshot = _snapshot_from_pi_payload(payload)
            if not snapshot.client_secret:
                raise ExternalServiceUnavailableError(
                    "Stripe PaymentIntent response omitted client_secret.",
                    code="PAYMENT_STATUS_UNCERTAIN",
                )
            if (
                snapshot.amount_cents != amount_cents
                or snapshot.currency != currency.upper()
                or (
                    snapshot.order_id_metadata is not None
                    and snapshot.order_id_metadata != str(order_id)
                )
                or (
                    snapshot.status.strip().lower() == "succeeded"
                    and snapshot.amount_received_cents is not None
                    and snapshot.amount_received_cents != amount_cents
                )
            ):
                raise ExternalServiceUnavailableError(
                    "Stripe PaymentIntent response did not match order amount, currency, or "
                    "metadata.",
                    code="PAYMENT_STATUS_UNCERTAIN",
                    details=[{"order_id": str(order_id)}],
                )
            return PaymentInitiationResult(
                payment_intent_id=snapshot.payment_intent_id,
                client_secret=snapshot.client_secret,
                payment_status=map_stripe_intent_status(snapshot.status),
            )

        stripe_code, message = _parse_stripe_error(response)
        if (
            response.status_code in _TERMINAL_DEFINITIVE_REJECTION_HTTP_CODES
            and stripe_code != "lock_timeout"
        ):
            raise PaymentRejectedError(
                message,
                details=[
                    {
                        "order_id": str(order_id),
                        **({"stripe_code": stripe_code} if stripe_code else {}),
                    }
                ],
            )
        raise ExternalServiceUnavailableError(
            "Stripe payment initiation status is uncertain.",
            code="PAYMENT_STATUS_UNCERTAIN",
            details=[{"order_id": str(order_id)}],
        )

    async def retrieve_payment_intent(
        self,
        *,
        payment_intent_id: str,
    ) -> StripePaymentIntentSnapshot | None:
        response = await self._request("GET", f"/v1/payment_intents/{payment_intent_id}")
        if response.status_code == 404:
            return None
        if (
            response.status_code in _RETRYABLE_UNCERTAIN_HTTP_CODES
            or response.status_code >= 500
            or response.status_code != 200
        ):
            raise ExternalServiceUnavailableError(
                "Unable to retrieve authoritative PaymentIntent state from Stripe.",
                code="PAYMENT_STATUS_UNCERTAIN",
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ExternalServiceUnavailableError(
                "Invalid JSON response from Stripe PaymentIntent retrieve.",
                code="PAYMENT_STATUS_UNCERTAIN",
            ) from exc
        if not isinstance(payload, dict):
            raise ExternalServiceUnavailableError(
                "Unexpected Stripe PaymentIntent response structure.",
                code="PAYMENT_STATUS_UNCERTAIN",
            )
        return _snapshot_from_pi_payload(payload)

    async def cancel_payment_intent(
        self,
        *,
        payment_intent_id: str,
        idempotency_key: str,
    ) -> StripePaymentIntentSnapshot:
        response = await self._request(
            "POST",
            f"/v1/payment_intents/{payment_intent_id}/cancel",
            idempotency_key=idempotency_key,
        )
        if response.status_code == 200:
            try:
                payload = response.json()
            except ValueError as exc:
                raise ExternalServiceUnavailableError(
                    "Invalid JSON response from Stripe PaymentIntent cancel.",
                    code="PAYMENT_STATUS_UNCERTAIN",
                ) from exc
            if isinstance(payload, dict):
                return _snapshot_from_pi_payload(payload)
            raise ExternalServiceUnavailableError(
                "Unexpected Stripe PaymentIntent cancel response structure.",
                code="PAYMENT_STATUS_UNCERTAIN",
            )

        stripe_code, _msg = _parse_stripe_error(response)
        if stripe_code == "payment_intent_unexpected_state":
            latest = await self.retrieve_payment_intent(payment_intent_id=payment_intent_id)
            if latest is not None:
                return latest

        raise ExternalServiceUnavailableError(
            "Unable to confirm PaymentIntent cancellation with Stripe.",
            code="PAYMENT_STATUS_UNCERTAIN",
        )

    async def create_refund(
        self,
        *,
        payment_intent_id: str,
        amount_cents: int,
        reason: str,
        idempotency_key: str,
    ) -> StripeRefundResult:
        response = await self._request(
            "POST",
            "/v1/refunds",
            idempotency_key=idempotency_key,
            data={
                "payment_intent": payment_intent_id,
                "amount": str(amount_cents),
                "metadata[system_reason]": reason[:200],
                "metadata[idempotency_key]": idempotency_key[:500],
            },
        )
        if response.status_code == 200:
            try:
                payload = response.json()
            except ValueError as exc:
                raise ExternalServiceUnavailableError(
                    "Invalid JSON response from Stripe Refund creation.",
                    code="PAYMENT_STATUS_UNCERTAIN",
                ) from exc
            if not isinstance(payload, dict) or not isinstance(payload.get("id"), str):
                raise ExternalServiceUnavailableError(
                    "Unexpected Stripe Refund response structure.",
                    code="PAYMENT_STATUS_UNCERTAIN",
                )
            raw_status = payload.get("status")
            raw_amount = payload.get("amount")
            return StripeRefundResult(
                stripe_refund_id=payload["id"],
                status=str(raw_status) if isinstance(raw_status, str) else "pending",
                amount_cents=raw_amount if isinstance(raw_amount, int) else amount_cents,
            )

        stripe_code, message = _parse_stripe_error(response)
        if (
            response.status_code in _TERMINAL_DEFINITIVE_REJECTION_HTTP_CODES
            and stripe_code
            not in (
                None,
                "lock_timeout",
            )
        ):
            raise ValidationDomainError(
                message,
                code="STRIPE_REFUND_REJECTED",
            )
        raise ExternalServiceUnavailableError(
            "Stripe refund status is uncertain.",
            code="PAYMENT_STATUS_UNCERTAIN",
        )

    async def retrieve_refund(
        self,
        *,
        refund_id: str,
    ) -> StripeRefundSnapshot | None:
        response = await self._request("GET", f"/v1/refunds/{refund_id}")
        if response.status_code == 404:
            return None
        if (
            response.status_code in _RETRYABLE_UNCERTAIN_HTTP_CODES
            or response.status_code >= 500
            or response.status_code != 200
        ):
            raise ExternalServiceUnavailableError(
                "Unable to retrieve authoritative Refund state from Stripe.",
                code="PAYMENT_STATUS_UNCERTAIN",
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ExternalServiceUnavailableError(
                "Invalid JSON response from Stripe Refund retrieve.",
                code="PAYMENT_STATUS_UNCERTAIN",
            ) from exc
        if not isinstance(payload, dict):
            raise ExternalServiceUnavailableError(
                "Unexpected Stripe Refund response structure.",
                code="PAYMENT_STATUS_UNCERTAIN",
            )
        return _snapshot_from_refund_payload(payload)

    async def find_refund_by_idempotency_key(
        self,
        *,
        payment_intent_id: str,
        idempotency_key: str,
    ) -> StripeRefundSnapshot | None:
        target_key = idempotency_key[:500]
        starting_after: str | None = None
        seen_cursors: set[str] = set()
        matches: list[StripeRefundSnapshot] = []
        seen_refund_ids: set[str] = set()
        while True:
            params: dict[str, str] = {
                "payment_intent": payment_intent_id,
                "limit": "100",
            }
            if starting_after is not None:
                params["starting_after"] = starting_after
            response = await self._request("GET", "/v1/refunds", params=params)
            if response.status_code != 200:
                raise ExternalServiceUnavailableError(
                    "Unable to query Stripe refunds by PaymentIntent.",
                    code="PAYMENT_STATUS_UNCERTAIN",
                )
            try:
                body = response.json()
            except ValueError as exc:
                raise ExternalServiceUnavailableError(
                    "Invalid JSON response from Stripe /v1/refunds.",
                    code="PAYMENT_STATUS_UNCERTAIN",
                ) from exc
            raw_data = body.get("data") if isinstance(body, dict) else None
            if not isinstance(body, dict) or not isinstance(raw_data, list):
                raise ExternalServiceUnavailableError(
                    "Unexpected Stripe list response structure from /v1/refunds.",
                    code="PAYMENT_STATUS_UNCERTAIN",
                )
            page: list[dict[str, Any]] = []
            for item in raw_data:
                if not isinstance(item, dict):
                    raise ExternalServiceUnavailableError(
                        "Unexpected item in Stripe /v1/refunds data list.",
                        code="PAYMENT_STATUS_UNCERTAIN",
                    )
                page.append(item)
                snapshot = _snapshot_from_refund_payload(item)
                if (
                    snapshot.idempotency_key_metadata == target_key
                    and snapshot.payment_intent_id in (None, payment_intent_id)
                    and snapshot.stripe_refund_id not in seen_refund_ids
                ):
                    seen_refund_ids.add(snapshot.stripe_refund_id)
                    matches.append(snapshot)
                    if len(matches) > 1:
                        raise ExternalServiceUnavailableError(
                            "Multiple Stripe refunds matched idempotency key metadata.",
                            code="REFUND_VERIFICATION_MISMATCH",
                        )
            if not body.get("has_more"):
                break
            if not page:
                raise ExternalServiceUnavailableError(
                    "Stripe /v1/refunds reported has_more=true with an empty page.",
                    code="PAYMENT_STATUS_UNCERTAIN",
                )
            last_id = page[-1].get("id")
            if not isinstance(last_id, str) or not last_id or last_id in seen_cursors:
                raise ExternalServiceUnavailableError(
                    "Stripe /v1/refunds pagination cursor failed to advance.",
                    code="PAYMENT_STATUS_UNCERTAIN",
                )
            seen_cursors.add(last_id)
            starting_after = last_id
        return matches[0] if len(matches) == 1 else None

    async def _list_paginated(
        self,
        path: str,
        *,
        created_gte: datetime,
        created_lt: datetime,
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        starting_after: str | None = None
        seen_cursors: set[str] = set()
        gte_ts = str(int(created_gte.timestamp()))
        lt_ts = str(int(created_lt.timestamp()))

        while True:
            params: dict[str, str] = {
                "created[gte]": gte_ts,
                "created[lt]": lt_ts,
                "limit": "100",
            }
            if starting_after is not None:
                params["starting_after"] = starting_after
            response = await self._request("GET", path, params=params)
            if response.status_code != 200:
                raise ExternalServiceUnavailableError(
                    f"Stripe list request {path} failed with HTTP {response.status_code}.",
                    code="PAYMENT_STATUS_UNCERTAIN",
                )
            try:
                body = response.json()
            except ValueError as exc:
                raise ExternalServiceUnavailableError(
                    f"Invalid JSON returned from Stripe {path}.",
                    code="PAYMENT_STATUS_UNCERTAIN",
                ) from exc
            raw_data = body.get("data") if isinstance(body, dict) else None
            if not isinstance(body, dict) or not isinstance(raw_data, list):
                raise ExternalServiceUnavailableError(
                    f"Unexpected Stripe list response structure from {path}.",
                    code="PAYMENT_STATUS_UNCERTAIN",
                )
            page: list[dict[str, Any]] = []
            for item in raw_data:
                if not isinstance(item, dict):
                    raise ExternalServiceUnavailableError(
                        f"Unexpected item in Stripe {path} data list.",
                        code="PAYMENT_STATUS_UNCERTAIN",
                    )
                page.append(item)
            results.extend(page)
            if not body.get("has_more"):
                break
            if not page:
                raise ExternalServiceUnavailableError(
                    f"Stripe {path} reported has_more=true with an empty page.",
                    code="PAYMENT_STATUS_UNCERTAIN",
                )
            last_id = page[-1].get("id")
            if not isinstance(last_id, str) or not last_id or last_id in seen_cursors:
                raise ExternalServiceUnavailableError(
                    f"Stripe {path} pagination cursor failed to advance.",
                    code="PAYMENT_STATUS_UNCERTAIN",
                )
            seen_cursors.add(last_id)
            starting_after = last_id

        return results

    async def list_payment_intents(
        self,
        *,
        created_gte: datetime,
        created_lt: datetime,
    ) -> list[StripePaymentIntentSnapshot]:
        """List Stripe PaymentIntents created in [created_gte, created_lt)."""
        raw_items = await self._list_paginated(
            "/v1/payment_intents",
            created_gte=created_gte,
            created_lt=created_lt,
        )
        return [_snapshot_from_pi_payload(item) for item in raw_items]

    async def list_refunds(
        self,
        *,
        created_gte: datetime,
        created_lt: datetime,
    ) -> list[StripeRefundSnapshot]:
        """List Stripe Refunds created in [created_gte, created_lt)."""
        raw_items = await self._list_paginated(
            "/v1/refunds",
            created_gte=created_gte,
            created_lt=created_lt,
        )
        return [_snapshot_from_refund_payload(item) for item in raw_items]


class DeferredPaymentGateway:
    """Local/test deterministic gateway placeholder when STRIPE_SECRET_KEY is unset.

    In `local` and `test` environments, creates deterministic pending PaymentIntents, cancellations,
    and refunds so end-to-end workflows can execute without network calls. In `staging` and
    `production`, fails closed with `PAYMENT_STATUS_UNCERTAIN` so real Stripe wiring is mandatory.
    """

    def __init__(self, *, app_env: str) -> None:
        self._app_env = app_env
        self._intents: dict[str, StripePaymentIntentSnapshot] = {}

    def _require_non_prod_env(self, order_id: UUID | None = None) -> None:
        if self._app_env not in ("local", "test"):
            details = [{"order_id": str(order_id)}] if order_id is not None else []
            raise ExternalServiceUnavailableError(
                "Payment gateway integration is not configured for this environment.",
                code="PAYMENT_STATUS_UNCERTAIN",
                details=details,
            )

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
        _ = (order_number, amount_eur)
        self._require_non_prod_env(order_id)
        suffix = idempotency_key.removeprefix("pi_create_")
        intent_id = f"pi_pending_{suffix}"
        secret = f"{intent_id}_secret_local"
        self._intents[intent_id] = StripePaymentIntentSnapshot(
            payment_intent_id=intent_id,
            status="requires_payment_method",
            amount_cents=amount_cents,
            currency=currency.upper(),
            client_secret=secret,
            order_id_metadata=str(order_id),
        )
        return PaymentInitiationResult(
            payment_intent_id=intent_id,
            client_secret=secret,
            payment_status=PaymentStatus.REQUIRES_PAYMENT,
        )

    async def retrieve_payment_intent(
        self,
        *,
        payment_intent_id: str,
    ) -> StripePaymentIntentSnapshot | None:
        self._require_non_prod_env()
        return self._intents.get(payment_intent_id)

    async def cancel_payment_intent(
        self,
        *,
        payment_intent_id: str,
        idempotency_key: str,
    ) -> StripePaymentIntentSnapshot:
        _ = idempotency_key
        self._require_non_prod_env()
        existing = self._intents.get(payment_intent_id)
        canceled = StripePaymentIntentSnapshot(
            payment_intent_id=payment_intent_id,
            status="canceled",
            amount_cents=existing.amount_cents if existing is not None else 0,
            currency=existing.currency if existing is not None else "EUR",
            client_secret=(
                existing.client_secret
                if existing is not None
                else f"{payment_intent_id}_secret_local"
            ),
            order_id_metadata=existing.order_id_metadata if existing is not None else None,
        )
        self._intents[payment_intent_id] = canceled
        return canceled

    async def create_refund(
        self,
        *,
        payment_intent_id: str,
        amount_cents: int,
        reason: str,
        idempotency_key: str,
    ) -> StripeRefundResult:
        _ = (payment_intent_id, reason)
        self._require_non_prod_env()
        return StripeRefundResult(
            stripe_refund_id=f"re_local_{idempotency_key}",
            status="succeeded",
            amount_cents=amount_cents,
        )

    async def retrieve_refund(
        self,
        *,
        refund_id: str,
    ) -> StripeRefundSnapshot | None:
        _ = refund_id
        self._require_non_prod_env()
        return None

    async def find_refund_by_idempotency_key(
        self,
        *,
        payment_intent_id: str,
        idempotency_key: str,
    ) -> StripeRefundSnapshot | None:
        _ = (payment_intent_id, idempotency_key)
        self._require_non_prod_env()
        return None

    async def list_payment_intents(
        self,
        *,
        created_gte: datetime,
        created_lt: datetime,
    ) -> list[StripePaymentIntentSnapshot]:
        _ = (created_gte, created_lt)
        self._require_non_prod_env()
        return []

    async def list_refunds(
        self,
        *,
        created_gte: datetime,
        created_lt: datetime,
    ) -> list[StripeRefundSnapshot]:
        _ = (created_gte, created_lt)
        self._require_non_prod_env()
        return []


def _snapshot_from_sim_model(
    model: LocalSimulatedPaymentIntentModel,
) -> StripePaymentIntentSnapshot:
    return StripePaymentIntentSnapshot(
        payment_intent_id=model.payment_intent_id,
        status=model.status,
        amount_cents=model.amount_cents,
        currency=model.currency.upper(),
        client_secret=model.client_secret,
        order_id_metadata=str(model.order_id),
        amount_received_cents=model.amount_received_cents,
        created_at=model.created_at,
    )


class LocalSimulatedPaymentGateway(DeferredPaymentGateway):
    """DB-backed local-only PaymentIntent adapter for APP_ENV='local' browser/dev flows."""

    def __init__(
        self,
        *,
        app_env: str,
        uow_factory: Callable[[], "UnitOfWork"] | None = None,
        repo_factory: Callable[
            ["AsyncSession"], PaymentWebhookRepository
        ] = SqlAlchemyPaymentWebhookRepository,
        now_fn: Callable[[], datetime] = _utc_now,
    ) -> None:
        if app_env != "local":
            raise ValueError("LocalSimulatedPaymentGateway can only be used in APP_ENV='local'.")
        super().__init__(app_env=app_env)
        self._uow_factory = uow_factory
        self._repo_factory = repo_factory
        self._now_fn = now_fn

    def _require_uow_factory(self) -> Callable[[], "UnitOfWork"]:
        if self._uow_factory is None:
            raise RuntimeError(
                "LocalSimulatedPaymentGateway requires uow_factory for durable simulated state."
            )
        return self._uow_factory

    def _require_non_prod_env(self, order_id: UUID | None = None) -> None:
        if self._app_env != "local":
            details = [{"order_id": str(order_id)}] if order_id is not None else []
            raise ExternalServiceUnavailableError(
                "Local payment simulation is forbidden outside APP_ENV='local'.",
                code="PAYMENT_STATUS_UNCERTAIN",
                details=details,
            )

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
        _ = (order_number, amount_eur)
        self._require_non_prod_env(order_id)
        normalized_currency = currency.upper()
        if normalized_currency != "EUR":
            raise ValidationDomainError(
                f"Simulated payments only support EUR currency; got '{currency}'.",
                code="PAYMENT_CURRENCY_MISMATCH",
            )
        if amount_cents < 0:
            raise ValidationDomainError(
                "Simulated payment amount must be non-negative.",
                code="PAYMENT_AMOUNT_MISMATCH",
            )

        suffix = idempotency_key.removeprefix("pi_create_")
        intent_id = f"pi_sim_{suffix}"
        secret = f"{intent_id}_secret_sim"
        now = self._now_fn()

        uow_factory = self._require_uow_factory()
        async with uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            await repo.try_insert_simulated_payment_intent(
                LocalSimulatedPaymentIntentModel(
                    id=uuid4(),
                    payment_intent_id=intent_id,
                    order_id=order_id,
                    status="requires_payment_method",
                    amount_cents=amount_cents,
                    amount_received_cents=None,
                    currency=normalized_currency,
                    client_secret=secret,
                    created_at=now,
                    updated_at=now,
                )
            )
            row = await repo.get_simulated_payment_intent(intent_id, for_update=True)
            if row is None:
                existing_for_order = await repo.get_simulated_payment_intent_by_order_id(
                    order_id, for_update=True
                )
                if existing_for_order is not None:
                    raise ConflictError(
                        "Order is already bound to a different simulated PaymentIntent.",
                        code="PAYMENT_VERIFICATION_MISMATCH",
                    )
                raise ExternalServiceUnavailableError(
                    "Unable to persist local simulated PaymentIntent.",
                    code="PAYMENT_STATUS_UNCERTAIN",
                    details=[{"order_id": str(order_id)}],
                )
            if (
                row.order_id != order_id
                or row.amount_cents != amount_cents
                or row.currency.upper() != normalized_currency
            ):
                raise ConflictError(
                    "Simulated PaymentIntent does not match order details.",
                    code="PAYMENT_VERIFICATION_MISMATCH",
                )
            result = PaymentInitiationResult(
                payment_intent_id=row.payment_intent_id,
                client_secret=row.client_secret,
                payment_status=map_stripe_intent_status(row.status),
            )
            await uow.commit()
            return result

    async def retrieve_payment_intent(
        self,
        *,
        payment_intent_id: str,
    ) -> StripePaymentIntentSnapshot | None:
        self._require_non_prod_env()
        uow_factory = self._require_uow_factory()
        async with uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            row = await repo.get_simulated_payment_intent(payment_intent_id, for_update=False)
            await uow.commit()
            return _snapshot_from_sim_model(row) if row is not None else None

    async def cancel_payment_intent(
        self,
        *,
        payment_intent_id: str,
        idempotency_key: str,
    ) -> StripePaymentIntentSnapshot:
        _ = idempotency_key
        self._require_non_prod_env()
        uow_factory = self._require_uow_factory()
        async with uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            row = await repo.get_simulated_payment_intent(payment_intent_id, for_update=True)
            if row is None:
                raise ExternalServiceUnavailableError(
                    "Simulated PaymentIntent does not exist.",
                    code="PAYMENT_STATUS_UNCERTAIN",
                )
            if row.status == "succeeded":
                snap = _snapshot_from_sim_model(row)
                await uow.commit()
                return snap
            if row.status != "canceled":
                row.status = "canceled"
                row.amount_received_cents = None
                row.updated_at = self._now_fn()
            snap = _snapshot_from_sim_model(row)
            await uow.commit()
            return snap

    async def _simulate_payment_outcome_in_tx(
        self,
        repo: PaymentWebhookRepository,
        *,
        payment_intent_id: str,
        order_id: UUID,
        amount_cents: int,
        outcome: Literal["succeeded", "canceled"],
        currency: str,
    ) -> StripePaymentIntentSnapshot:
        self._require_non_prod_env(order_id)
        if not payment_intent_id.startswith("pi_sim_"):
            raise ValidationDomainError(
                "Only local simulated PaymentIntents can be simulated.",
                code="INVALID_SIMULATED_PAYMENT_INTENT",
            )
        if currency.upper() != "EUR":
            raise ValidationDomainError(
                f"Simulated payments only support EUR currency; got '{currency}'.",
                code="PAYMENT_CURRENCY_MISMATCH",
            )
        row = await repo.get_simulated_payment_intent(payment_intent_id, for_update=True)
        if row is None:
            raise NotFoundError(
                "Simulated PaymentIntent does not exist.",
                code="SIMULATED_PAYMENT_INTENT_NOT_FOUND",
            )
        if (
            row.order_id != order_id
            or row.amount_cents != amount_cents
            or row.currency.upper() != "EUR"
        ):
            raise ConflictError(
                "Simulated PaymentIntent does not match order, amount, or EUR currency.",
                code="PAYMENT_VERIFICATION_MISMATCH",
            )
        if row.status == outcome:
            if outcome == "succeeded" and row.amount_received_cents != amount_cents:
                raise ConflictError(
                    "Simulated PaymentIntent received amount does not match expected amount.",
                    code="PAYMENT_VERIFICATION_MISMATCH",
                )
            return _snapshot_from_sim_model(row)
        if row.status in ("succeeded", "canceled"):
            raise ConflictError(
                f"Simulated PaymentIntent in status '{row.status}' cannot transition to "
                f"'{outcome}'.",
                code="INVALID_PAYMENT_STATE",
            )
        row.status = outcome
        row.amount_received_cents = amount_cents if outcome == "succeeded" else None
        row.updated_at = self._now_fn()
        return _snapshot_from_sim_model(row)

    async def simulate_payment_outcome(
        self,
        *,
        payment_intent_id: str,
        order_id: UUID,
        amount_cents: int,
        outcome: Literal["succeeded", "canceled"],
        currency: str = "EUR",
        repo: PaymentWebhookRepository | None = None,
    ) -> StripePaymentIntentSnapshot:
        """Transition an existing local simulated PaymentIntent with DB locking and validation."""
        if repo is not None:
            return await self._simulate_payment_outcome_in_tx(
                repo,
                payment_intent_id=payment_intent_id,
                order_id=order_id,
                amount_cents=amount_cents,
                outcome=outcome,
                currency=currency,
            )
        uow_factory = self._require_uow_factory()
        async with uow_factory() as uow:
            tx_repo = self._repo_factory(uow.session)
            snap = await self._simulate_payment_outcome_in_tx(
                tx_repo,
                payment_intent_id=payment_intent_id,
                order_id=order_id,
                amount_cents=amount_cents,
                outcome=outcome,
                currency=currency,
            )
            await uow.commit()
            return snap
