import asyncio
import hashlib
import hmac
import json
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx
import jwt

from app.core.exceptions import AuthenticationError
from app.core.security import decrypt_outbox_secret
from app.modules.notifications.schemas import OutboxJobType

logger = logging.getLogger(__name__)


class OutboxDispatchError(Exception):
    """Error raised when an outbox dispatcher fails to deliver a notification/task."""

    def __init__(self, message: str, *, permanent: bool = False) -> None:
        super().__init__(message)
        self.permanent = permanent


@dataclass(frozen=True, slots=True)
class RenderedEmail:
    """Rendered transactional email subject and bodies."""

    subject: str
    body_text: str
    body_html: str | None = None


class EmailDispatcher(Protocol):
    """Outbound transactional email transport contract."""

    async def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        body_text: str,
        body_html: str | None = None,
    ) -> None: ...


class PushDispatcher(Protocol):
    """Outbound mobile push notification transport contract."""

    async def send_push(
        self,
        *,
        tokens: Sequence[str],
        title: str,
        body: str,
        data: dict[str, str],
    ) -> list[str]:
        """Deliver push notification to tokens; return unregistered/invalid tokens to deactivate."""
        ...


def render_outbox_email(
    job_type: str,
    payload: dict[str, Any],
    *,
    outbox_encryption_key: str,
) -> RenderedEmail:
    """Render subject and plain-text body for supported email outbox payloads."""
    if job_type == OutboxJobType.EMAIL_PASSWORD_RESET.value:
        user_id = str(payload.get("user_id") or "")
        encrypted_token = str(payload.get("encrypted_reset_token") or "")
        expires_at = str(payload.get("expires_at") or "")
        try:
            raw_token = decrypt_outbox_secret(
                encrypted_token,
                key=outbox_encryption_key,
                associated_data=f"password_reset:{user_id}",
            )
        except AuthenticationError as exc:
            raise OutboxDispatchError(
                "Unable to decrypt password reset token payload.",
                permanent=True,
            ) from exc
        body = (
            "A password reset was requested for your Grocery Store account.\n\n"
            f"Reset token: {raw_token}\n"
            f"Expires at: {expires_at}\n\n"
            "If you did not request this, you can safely ignore this email."
        )
        return RenderedEmail(subject="Reset your Grocery Store password", body_text=body)

    event = str(payload.get("event") or "NOTIFICATION")
    order_number = str(payload.get("order_number") or "")
    builders: dict[str, tuple[str, str]] = {
        "ORDER_CONFIRMED": (
            f"Order {order_number} confirmed",
            (
                f"Thank you! Order {order_number} is confirmed for EUR "
                f"{payload.get('total_amount', '0.00')}."
            ),
        ),
        "ORDER_PACKED": (
            f"Order {order_number} has been packed",
            (
                f"Your order {order_number} is packed. "
                f"Adjustment refund: EUR {payload.get('adjustment_refund_amount', '0.00')}."
            ),
        ),
        "ORDER_ADJUSTMENT_REFUND": (
            f"Refund processed for order {order_number}",
            (
                f"A partial refund of EUR {payload.get('refund_amount', '0.00')} was issued "
                f"for order {order_number} (ref: {payload.get('stripe_refund_id', '')})."
            ),
        ),
        "ORDER_MANUAL_REFUND": (
            f"Refund processed for order {order_number}",
            (
                f"A refund of EUR {payload.get('refund_amount', '0.00')} was issued "
                f"for order {order_number} (ref: {payload.get('stripe_refund_id', '')})."
            ),
        ),
        "ORDER_CANCELLED": (
            f"Order {order_number} cancelled",
            (
                f"Your order {order_number} has been cancelled. "
                f"Refund amount: EUR {payload.get('refund_amount', '0.00')}."
            ),
        ),
        "ORDER_OUT_FOR_DELIVERY": (
            f"Order {order_number} is out for delivery",
            (
                f"Your order {order_number} is out for delivery with "
                f"{payload.get('driver_name', 'our driver')} "
                f"(attempt #{payload.get('attempt_number', 1)})."
            ),
        ),
        "ORDER_DELIVERED": (
            f"Order {order_number} delivered",
            f"Your order {order_number} has been delivered.",
        ),
        "DELIVERY_FAILED": (
            f"Delivery attempt update for order {order_number}",
            (
                f"Delivery attempt #{payload.get('attempt_number', 1)} for order {order_number} "
                f"did not complete: {payload.get('reason', 'Delivery unsuccessful')}."
            ),
        ),
        "ORDER_READY_FOR_COLLECTION": (
            f"Order {order_number} is ready for collection",
            (
                f"Your order {order_number} is ready in zone {payload.get('staging_zone', '')}. "
                f"Present pickup code {payload.get('pickup_code', '')} at collection desk."
            ),
        ),
        "ORDER_COLLECTED": (
            f"Order {order_number} collected",
            f"Your Click & Collect order {order_number} has been handed over. Thank you!",
        ),
        "EXPIRY_RACE_AUTO_REFUND": (
            f"Automatic refund for expired order {order_number}",
            (
                f"Payment arrived after reservation expiry for order {order_number}. "
                f"An automatic refund of EUR {payload.get('refund_amount', '0.00')} was initiated."
            ),
        ),
        "RECONCILIATION_MISMATCH_ALERT": (
            f"Stripe reconciliation mismatch alert ({payload.get('discrepancy_count', 0)} issues)",
            (
                f"Reconciliation run {payload.get('run_id', '')} for window "
                f"{payload.get('period_start', '')} to {payload.get('period_end', '')} found "
                f"{payload.get('discrepancy_count', 0)} discrepancies "
                f"(Stripe net EUR {payload.get('stripe_net_eur', '0.00')} vs ledger EUR "
                f"{payload.get('ledger_net_eur', '0.00')})."
            ),
        ),
        "REFUND_REQUEST_COMPLETED": (
            f"Refund approved for order {order_number}",
            (
                f"Your refund request {payload.get('request_number', '')} for order {order_number} "
                f"has been refunded for EUR {payload.get('refund_amount', '0.00')} "
                f"(ref: {payload.get('stripe_refund_id', '')})."
            ),
        ),
        "REFUND_REQUEST_REJECTED": (
            f"Refund request update for order {order_number}",
            (
                f"Your refund request {payload.get('request_number', '')} for order {order_number} "
                f"was not approved: {payload.get('resolution_note', 'Outside policy')}."
            ),
        ),
        "RETURN_AUTHORIZED": (
            f"Return authorized for order {order_number}",
            (
                f"Your return {payload.get('return_number', '')} for order {order_number} "
                f"has been authorized via {payload.get('return_method', '')}."
            ),
        ),
        "RETURN_INSPECTED": (
            f"Return inspected for order {order_number}",
            (
                f"Your return {payload.get('return_number', '')} for order {order_number} "
                f"has been received and inspected."
            ),
        ),
    }
    if event in builders:
        subject, text = builders[event]
        return RenderedEmail(subject=subject, body_text=text)

    custom_subject = str(payload.get("subject") or f"Store notification ({event})")
    custom_body = str(payload.get("body") or json.dumps(payload, default=str))
    return RenderedEmail(subject=custom_subject, body_text=custom_body)


class LoggingEmailDispatcher:
    """Development/test email dispatcher that emits safe structured logs without PII secrets."""

    async def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        body_text: str,
        body_html: str | None = None,
    ) -> None:
        del body_text, body_html
        logger.info(
            "outbox.email.dispatched",
            extra={"recipient_domain": to_email.partition("@")[2], "subject": subject},
        )


class LoggingPushDispatcher:
    """Development/test push dispatcher that logs delivery and reports zero stale tokens."""

    async def send_push(
        self,
        *,
        tokens: Sequence[str],
        title: str,
        body: str,
        data: dict[str, str],
    ) -> list[str]:
        del body, data
        logger.info(
            "outbox.push.dispatched",
            extra={"token_count": len(tokens), "title": title},
        )
        return []


def _aws_hmac(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def _sign_aws_v4(
    *,
    method: str,
    host: str,
    path: str,
    body: bytes,
    region: str,
    service: str,
    access_key_id: str,
    secret_access_key: str,
    now: datetime,
) -> dict[str, str]:
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(body).hexdigest()
    canonical_headers = (
        f"content-type:application/json\n"
        f"host:{host}\n"
        f"x-amz-content-sha256:{payload_hash}\n"
        f"x-amz-date:{amz_date}\n"
    )
    signed_headers = "content-type;host;x-amz-content-sha256;x-amz-date"
    canonical_request = "\n".join(
        [method, path, "", canonical_headers, signed_headers, payload_hash]
    )
    credential_scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            credential_scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    k_date = _aws_hmac(f"AWS4{secret_access_key}".encode(), date_stamp)
    k_region = _aws_hmac(k_date, region)
    k_service = _aws_hmac(k_region, service)
    k_signing = _aws_hmac(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    authorization = (
        f"AWS4-HMAC-SHA256 Credential={access_key_id}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return {
        "Content-Type": "application/json",
        "Host": host,
        "X-Amz-Date": amz_date,
        "X-Amz-Content-Sha256": payload_hash,
        "Authorization": authorization,
    }


class SesEmailDispatcher:
    """AWS SES v2 outbound email dispatcher signed with AWS SigV4 over httpx."""

    def __init__(
        self,
        *,
        region: str,
        from_email: str,
        access_key_id: str,
        secret_access_key: str,
        http_client: httpx.AsyncClient | None = None,
        endpoint_url: str | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._region = region
        self._from_email = from_email
        self._access_key_id = access_key_id
        self._secret_access_key = secret_access_key
        self._http_client = http_client
        self._endpoint_url = endpoint_url or f"https://email.{region}.amazonaws.com"
        self._now_fn = now_fn or (lambda: datetime.now(UTC))

    async def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        body_text: str,
        body_html: str | None = None,
    ) -> None:
        host = httpx.URL(self._endpoint_url).host
        path = "/v2/email/outbound-emails"
        body_payload: dict[str, Any] = {
            "Text": {"Data": body_text, "Charset": "UTF-8"},
        }
        if body_html is not None:
            body_payload["Html"] = {"Data": body_html, "Charset": "UTF-8"}

        raw_body = json.dumps(
            {
                "FromEmailAddress": self._from_email,
                "Destination": {"ToAddresses": [to_email]},
                "Content": {
                    "Simple": {
                        "Subject": {"Data": subject, "Charset": "UTF-8"},
                        "Body": body_payload,
                    }
                },
            }
        ).encode("utf-8")

        headers = _sign_aws_v4(
            method="POST",
            host=host,
            path=path,
            body=raw_body,
            region=self._region,
            service="ses",
            access_key_id=self._access_key_id,
            secret_access_key=self._secret_access_key,
            now=self._now_fn(),
        )
        try:
            response = await self._post(
                f"{self._endpoint_url.rstrip('/')}{path}", raw_body, headers
            )
        except httpx.HTTPError as exc:
            raise OutboxDispatchError(f"SES transport failure: {exc}") from exc

        if response.status_code < 200 or response.status_code >= 300:
            raise OutboxDispatchError(
                f"SES returned HTTP {response.status_code}: {response.text[:300]}"
            )

    async def _post(self, url: str, raw_body: bytes, headers: dict[str, str]) -> httpx.Response:
        if self._http_client is not None:
            return await self._http_client.post(url, content=raw_body, headers=headers)
        async with httpx.AsyncClient(timeout=15.0) as client:
            return await client.post(url, content=raw_body, headers=headers)


_FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
_DEFAULT_GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"
_APPROVED_GOOGLE_TOKEN_HOSTS = frozenset({"oauth2.googleapis.com", "accounts.google.com"})
_APPROVED_GOOGLE_TOKEN_PATHS = frozenset({"/token", "/o/oauth2/token"})


def _validate_google_token_uri(raw_token_uri: str) -> str:
    """Restrict service-account token exchange to approved HTTPS Google OAuth endpoints."""
    parsed = urlsplit(raw_token_uri.strip())
    hostname = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port is not None
        or hostname not in _APPROVED_GOOGLE_TOKEN_HOSTS
        or parsed.path not in _APPROVED_GOOGLE_TOKEN_PATHS
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "FCM service account token_uri must be an approved HTTPS Google OAuth2 endpoint."
        )
    return f"https://{hostname}{parsed.path}"


class GoogleServiceAccountTokenProvider:
    """Mint and cache OAuth2 bearer tokens from a Google service-account JSON credential."""

    def __init__(
        self,
        service_account_json_or_path: str,
        *,
        http_client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.time,
        refresh_margin_seconds: int = 300,
    ) -> None:
        raw_input = service_account_json_or_path.strip()
        if raw_input.startswith("{"):
            raw_data = raw_input
        else:
            raw_data = Path(raw_input).read_text(encoding="utf-8")

        parsed = json.loads(raw_data)
        if not isinstance(parsed, dict):
            raise ValueError("FCM service account payload must be a JSON object.")

        client_email = parsed.get("client_email")
        private_key = parsed.get("private_key")
        token_uri = parsed.get("token_uri") or _DEFAULT_GOOGLE_TOKEN_URI
        if not isinstance(client_email, str) or not client_email.strip():
            raise ValueError("FCM service account JSON is missing client_email.")
        if not isinstance(private_key, str) or not private_key.strip():
            raise ValueError("FCM service account JSON is missing private_key.")
        if not isinstance(token_uri, str) or not token_uri.strip():
            raise ValueError("FCM service account JSON has invalid token_uri.")

        self._client_email = client_email.strip()
        self._private_key = private_key
        self._token_uri = _validate_google_token_uri(token_uri)
        self._http_client = http_client
        self._clock = clock
        self._refresh_margin_seconds = refresh_margin_seconds
        self._lock = asyncio.Lock()
        self._cached_token: str | None = None
        self._expires_at: float = 0.0

    async def get_token(self) -> str:
        """Return a valid cached OAuth2 access token, refreshing before expiry."""
        now = self._clock()
        if self._cached_token is not None and now < (
            self._expires_at - self._refresh_margin_seconds
        ):
            return self._cached_token

        async with self._lock:
            now = self._clock()
            if self._cached_token is not None and now < (
                self._expires_at - self._refresh_margin_seconds
            ):
                return self._cached_token

            issued_at = int(now)
            assertion = jwt.encode(
                {
                    "iss": self._client_email,
                    "scope": _FCM_SCOPE,
                    "aud": self._token_uri,
                    "iat": issued_at,
                    "exp": issued_at + 3600,
                },
                self._private_key,
                algorithm="RS256",
            )
            form_data = {
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion,
            }
            if self._http_client is not None:
                response = await self._http_client.post(self._token_uri, data=form_data)
            else:
                async with httpx.AsyncClient(timeout=10.0) as client:
                    response = await client.post(self._token_uri, data=form_data)

            if not (200 <= response.status_code < 300):
                raise OutboxDispatchError(
                    f"Google OAuth2 token exchange failed ({response.status_code})."
                )
            token_payload = response.json()
            access_token = token_payload.get("access_token")
            expires_in_raw = token_payload.get("expires_in", 3600)
            if not isinstance(access_token, str) or not access_token.strip():
                raise OutboxDispatchError("Google OAuth2 response omitted access_token.")
            expires_in = int(expires_in_raw) if isinstance(expires_in_raw, (int, float)) else 3600
            self._cached_token = access_token.strip()
            self._expires_at = self._clock() + max(expires_in, 60)
            return self._cached_token


class FcmPushDispatcher:
    """Firebase Cloud Messaging HTTP v1 push dispatcher with stale-token detection."""

    def __init__(
        self,
        *,
        project_id: str,
        access_token_provider: Callable[[], str | Awaitable[str]],
        http_client: httpx.AsyncClient | None = None,
        base_url: str = "https://fcm.googleapis.com",
    ) -> None:
        self._project_id = project_id
        self._access_token_provider = access_token_provider
        self._http_client = http_client
        self._base_url = base_url.rstrip("/")

    async def send_push(
        self,
        *,
        tokens: Sequence[str],
        title: str,
        body: str,
        data: dict[str, str],
    ) -> list[str]:
        if not tokens:
            return []

        maybe_token = self._access_token_provider()
        oauth_token = await maybe_token if isinstance(maybe_token, Awaitable) else maybe_token
        url = f"{self._base_url}/v1/projects/{self._project_id}/messages:send"
        headers = {
            "Authorization": f"Bearer {oauth_token}",
            "Content-Type": "application/json",
        }

        invalid_tokens: list[str] = []
        transient_errors: list[str] = []
        for token in tokens:
            payload = {
                "message": {
                    "token": token,
                    "notification": {"title": title, "body": body},
                    "data": {str(k): str(v) for k, v in data.items()},
                }
            }
            try:
                response = await self._post(url, payload, headers)
            except httpx.HTTPError as exc:
                transient_errors.append(str(exc))
                continue

            if 200 <= response.status_code < 300:
                continue

            if _is_unregistered_fcm_response(response):
                invalid_tokens.append(token)
            else:
                transient_errors.append(f"HTTP {response.status_code}: {response.text[:200]}")

        if transient_errors and len(transient_errors) == (len(tokens) - len(invalid_tokens)):
            raise OutboxDispatchError(
                f"FCM delivery failed for all deliverable tokens: {transient_errors[0]}"
            )
        if transient_errors:
            raise OutboxDispatchError(
                f"FCM partial delivery failure ({len(transient_errors)} errors): "
                f"{transient_errors[0]}"
            )
        return invalid_tokens

    async def _post(
        self,
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str],
    ) -> httpx.Response:
        if self._http_client is not None:
            return await self._http_client.post(url, json=payload, headers=headers)
        async with httpx.AsyncClient(timeout=15.0) as client:
            return await client.post(url, json=payload, headers=headers)


def _is_unregistered_fcm_response(response: httpx.Response) -> bool:
    if response.status_code not in (400, 404):
        return False
    try:
        data = response.json()
    except ValueError:
        return False
    error_obj = data.get("error")
    if not isinstance(error_obj, dict):
        return False
    details = error_obj.get("details")
    if isinstance(details, list):
        for detail in details:
            if isinstance(detail, dict) and detail.get("errorCode") == "UNREGISTERED":
                return True
    status_str = str(error_obj.get("status") or "")
    msg_str = str(error_obj.get("message") or "").lower()
    return status_str == "NOT_FOUND" or "not a valid fcm registration token" in msg_str
