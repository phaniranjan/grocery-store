import asyncio
import hashlib
import hmac
import html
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
from app.modules.notifications.models import NotificationCategory
from app.modules.notifications.schemas import OutboxJobType

logger = logging.getLogger(__name__)


class OutboxDispatchError(Exception):
    """Error raised when an outbox dispatcher fails to deliver a notification/task."""

    def __init__(self, message: str, *, permanent: bool = False) -> None:
        super().__init__(message)
        self.permanent = permanent


@dataclass(frozen=True, slots=True)
class RenderedEmail:
    """Rendered email subject, bodies, safe summary, and category metadata."""

    subject: str
    body_text: str
    body_html: str | None = None
    summary: str = ""
    category: NotificationCategory = NotificationCategory.TRANSACTIONAL
    event_type: str = "NOTIFICATION"
    order_number: str | None = None


class EmailDispatcher(Protocol):
    """Outbound transactional/marketing email provider contract."""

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


_MARKETING_EVENTS = frozenset(
    {
        "PROMOTIONAL_OFFER",
        "SPECIAL_CAMPAIGN",
        "LOYALTY_ANNOUNCEMENT",
        "MARKETING_CAMPAIGN",
    }
)


def classify_outbox_email_category(job_type: str, payload: dict[str, Any]) -> NotificationCategory:
    """Classify an email job into strict TRANSACTIONAL vs MARKETING categories."""
    if job_type == OutboxJobType.EMAIL_PASSWORD_RESET.value:
        return NotificationCategory.TRANSACTIONAL
    raw_cat = str(payload.get("category") or "").strip().upper()
    if raw_cat == NotificationCategory.MARKETING.value:
        return NotificationCategory.MARKETING
    event = str(payload.get("event") or "").strip().upper()
    if event in _MARKETING_EVENTS or event.startswith("MARKETING_"):
        return NotificationCategory.MARKETING
    return NotificationCategory.TRANSACTIONAL


def _build_branded_email_html(
    *,
    subject: str,
    body_text: str,
    category: NotificationCategory,
    order_number: str | None = None,
) -> str:
    """Render responsive, store-branded HTML clearly distinguishing transactional vs marketing."""
    is_marketing = category == NotificationCategory.MARKETING
    badge_label = (
        "Promotional & Rewards Offer" if is_marketing else "Transactional Account & Order Update"
    )
    badge_bg = "#fef3c7" if is_marketing else "#dcfce7"
    badge_fg = "#92400e" if is_marketing else "#166534"
    footer_note = (
        "You are receiving this promotional email because you opted in to marketing "
        "updates. You can withdraw marketing consent at any time in Account -> Notifications."
        if is_marketing
        else "This is an operational notification regarding your Grocery Store account or order."
    )
    escaped_subject = html.escape(subject)
    escaped_paragraphs = "".join(
        f'<p style="margin:0 0 12px 0;font-size:15px;line-height:1.55;color:#1c1917;">'
        f"{html.escape(line)}</p>"
        for line in body_text.splitlines()
        if line.strip()
    )
    order_chip = (
        f'<p style="margin:0 0 14px 0;font-size:13px;font-weight:600;color:#44403c;">'
        f"Order reference: {html.escape(order_number)}</p>"
        if order_number
        else ""
    )
    return (
        "<!DOCTYPE html>"
        '<html lang="en">'
        '<head><meta charset="utf-8" />'
        '<meta name="viewport" content="width=device-width,initial-scale=1" />'
        f"<title>{escaped_subject}</title></head>"
        '<body style="margin:0;padding:0;background-color:#f5f5f4;'
        'font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Helvetica,Arial,sans-serif;">'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" '
        'style="padding:20px 12px;">'
        '<tr><td align="center">'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" '
        'style="max-width:600px;background-color:#ffffff;border:1px solid #e7e5e4;'
        'border-radius:12px;overflow:hidden;">'
        '<tr><td style="background-color:#166534;padding:18px 24px;">'
        '<p style="margin:0;font-size:18px;font-weight:700;color:#ffffff;">Grocery Store</p>'
        "</td></tr>"
        '<tr><td style="padding:24px;">'
        f'<span style="display:inline-block;padding:4px 10px;border-radius:9999px;'
        f"background-color:{badge_bg};color:{badge_fg};font-size:12px;font-weight:600;"
        f'margin-bottom:14px;">{html.escape(badge_label)}</span>'
        f'<h1 style="margin:0 0 12px 0;font-size:20px;line-height:1.3;color:#1c1917;">'
        f"{escaped_subject}</h1>"
        f"{order_chip}"
        f"{escaped_paragraphs}"
        "</td></tr>"
        '<tr><td style="background-color:#fafaf9;border-top:1px solid #e7e5e4;'
        'padding:16px 24px;">'
        f'<p style="margin:0;font-size:12px;line-height:1.5;color:#57534e;">'
        f"{html.escape(footer_note)}</p>"
        "</td></tr>"
        "</table></td></tr></table></body></html>"
    )


def render_outbox_email(
    job_type: str,
    payload: dict[str, Any],
    *,
    outbox_encryption_key: str,
) -> RenderedEmail:
    """Render subject, plain text, responsive HTML, and safe summary for email outbox jobs."""
    category = classify_outbox_email_category(job_type, payload)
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
        subject = "Reset your Grocery Store password"
        body = (
            "A password reset was requested for your Grocery Store account.\n\n"
            f"Reset token: {raw_token}\n"
            f"Expires at: {expires_at}\n\n"
            "If you did not request this, you can safely ignore this email."
        )
        return RenderedEmail(
            subject=subject,
            body_text=body,
            body_html=_build_branded_email_html(
                subject=subject,
                body_text=(
                    "A password reset was requested for your Grocery Store account.\n"
                    "Use your single-use reset token from the email body "
                    f"(expires at {expires_at})."
                ),
                category=NotificationCategory.TRANSACTIONAL,
            ),
            summary="Password reset instructions were dispatched to your account email.",
            category=NotificationCategory.TRANSACTIONAL,
            event_type=OutboxJobType.EMAIL_PASSWORD_RESET.value,
        )

    event = str(payload.get("event") or "NOTIFICATION")
    order_number = str(payload.get("order_number") or "").strip() or None
    order_ref = order_number or ""
    builders: dict[str, tuple[str, str]] = {
        "ORDER_CONFIRMED": (
            f"Payment received & order {order_ref} confirmed",
            (
                f"Thank you! Payment succeeded and order {order_ref} is confirmed for EUR "
                f"{payload.get('total_amount', '0.00')}."
            ),
        ),
        "PAYMENT_ACTION_REQUIRED": (
            f"Action required to complete payment for order {order_ref}",
            (
                f"Your bank requires additional verification to complete payment for order "
                f"{order_ref}. Please return to your order page to finish authentication."
            ),
        ),
        "ORDER_PACKED": (
            f"Order {order_ref} has been packed",
            (
                f"Your order {order_ref} is packed. "
                f"Adjustment refund: EUR {payload.get('adjustment_refund_amount', '0.00')}."
            ),
        ),
        "ORDER_ADJUSTMENT_REFUND": (
            f"Refund processed for order {order_ref}",
            (
                f"A partial refund of EUR {payload.get('refund_amount', '0.00')} was issued "
                f"for order {order_ref} (ref: {payload.get('stripe_refund_id', '')})."
            ),
        ),
        "ORDER_MANUAL_REFUND": (
            f"Refund processed for order {order_ref}",
            (
                f"A refund of EUR {payload.get('refund_amount', '0.00')} was issued "
                f"for order {order_ref} (ref: {payload.get('stripe_refund_id', '')})."
            ),
        ),
        "ORDER_CANCELLED": (
            f"Order {order_ref} cancelled",
            (
                f"Your order {order_ref} has been cancelled. "
                f"Refund amount: EUR {payload.get('refund_amount', '0.00')}."
            ),
        ),
        "ORDER_OUT_FOR_DELIVERY": (
            f"Order {order_ref} is out for delivery",
            (
                f"Your order {order_ref} is out for delivery with "
                f"{payload.get('driver_name', 'our driver')} "
                f"(attempt #{payload.get('attempt_number', 1)})."
            ),
        ),
        "ORDER_DELIVERED": (
            f"Order {order_ref} delivered",
            f"Your order {order_ref} has been delivered.",
        ),
        "DELIVERY_FAILED": (
            f"Delivery attempt update for order {order_ref}",
            (
                f"Delivery attempt #{payload.get('attempt_number', 1)} for order {order_ref} "
                f"did not complete: {payload.get('reason', 'Delivery unsuccessful')}."
            ),
        ),
        "ORDER_READY_FOR_COLLECTION": (
            f"Order {order_ref} is ready for collection",
            (
                f"Your order {order_ref} is ready in zone {payload.get('staging_zone', '')}. "
                f"Present pickup code {payload.get('pickup_code', '')} at collection desk."
            ),
        ),
        "ORDER_COLLECTED": (
            f"Order {order_ref} collected",
            f"Your Click & Collect order {order_ref} has been handed over. Thank you!",
        ),
        "EXPIRY_RACE_AUTO_REFUND": (
            f"Automatic refund for expired order {order_ref}",
            (
                f"Payment arrived after reservation expiry for order {order_ref}. "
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
        "REFUND_REQUEST_UNDER_REVIEW": (
            f"Refund request in review for order {order_ref}",
            (
                f"Your refund request {payload.get('request_number', '')} for order {order_ref} "
                "is now under review by our store team."
            ),
        ),
        "REFUND_REQUEST_APPROVED": (
            f"Refund request approved for order {order_ref}",
            (
                f"Your refund request {payload.get('request_number', '')} for order {order_ref} "
                f"was approved for EUR {payload.get('refund_amount', '0.00')} "
                "and payment is processing."
            ),
        ),
        "REFUND_REQUEST_COMPLETED": (
            f"Refund approved for order {order_ref}",
            (
                f"Your refund request {payload.get('request_number', '')} for order {order_ref} "
                f"has been refunded for EUR {payload.get('refund_amount', '0.00')} "
                f"(ref: {payload.get('stripe_refund_id', '')})."
            ),
        ),
        "REFUND_REQUEST_REJECTED": (
            f"Refund request update for order {order_ref}",
            (
                f"Your refund request {payload.get('request_number', '')} for order {order_ref} "
                f"was not approved: {payload.get('resolution_note', 'Outside policy')}."
            ),
        ),
        "REFUND_REQUEST_CANCELLED": (
            f"Refund request cancelled for order {order_ref}",
            (
                f"Your refund request {payload.get('request_number', '')} for order {order_ref} "
                "has been cancelled."
            ),
        ),
        "RETURN_AUTHORIZED": (
            f"Return authorized for order {order_ref}",
            (
                f"Your return {payload.get('return_number', '')} for order {order_ref} "
                f"has been authorized via {payload.get('return_method', '')}."
            ),
        ),
        "RETURN_REJECTED": (
            f"Return request update for order {order_ref}",
            (
                f"Your return {payload.get('return_number', '')} for order {order_ref} "
                f"was not approved."
            ),
        ),
        "RETURN_RECEIVED": (
            f"Return received for order {order_ref}",
            (
                f"We have received your return {payload.get('return_number', '')} for order "
                f"{order_ref} and scheduled inspection."
            ),
        ),
        "RETURN_INSPECTED": (
            f"Return inspected for order {order_ref}",
            (
                f"Your return {payload.get('return_number', '')} for order {order_ref} "
                f"has been received and inspected."
            ),
        ),
        "RETURN_CANCELLED": (
            f"Return cancelled for order {order_ref}",
            (
                f"Your return {payload.get('return_number', '')} for order {order_ref} "
                "has been cancelled."
            ),
        ),
        "PROMOTIONAL_OFFER": (
            str(payload.get("subject") or "Latest Grocery Store offers"),
            str(payload.get("body") or "Explore our latest seasonal grocery offers and savings."),
        ),
        "LOYALTY_ANNOUNCEMENT": (
            str(payload.get("subject") or "Grocery Store Loyalty & Rewards update"),
            str(
                payload.get("body")
                or "Check your loyalty wallet for the latest points and rewards opportunities."
            ),
        ),
        "SPECIAL_CAMPAIGN": (
            str(payload.get("subject") or "Grocery Store seasonal campaign"),
            str(payload.get("body") or "Seasonal highlights from Grocery Store."),
        ),
    }
    if event in builders:
        subject, text = builders[event]
        safe_summary = text
        if event == "ORDER_READY_FOR_COLLECTION":
            # Keep secret pickup code out of history log summary while preserving email content
            safe_summary = (
                f"Your order {order_ref} is ready in zone {payload.get('staging_zone', '')} "
                "for collection."
            )
        return RenderedEmail(
            subject=subject,
            body_text=text,
            body_html=_build_branded_email_html(
                subject=subject,
                body_text=text,
                category=category,
                order_number=order_number,
            ),
            summary=safe_summary,
            category=category,
            event_type=event,
            order_number=order_number,
        )

    custom_subject = str(payload.get("subject") or f"Store notification ({event})")
    custom_body = str(payload.get("body") or payload.get("summary") or f"Notification for {event}.")
    return RenderedEmail(
        subject=custom_subject,
        body_text=custom_body,
        body_html=_build_branded_email_html(
            subject=custom_subject,
            body_text=custom_body,
            category=category,
            order_number=order_number,
        ),
        summary=custom_body[:400],
        category=category,
        event_type=event,
        order_number=order_number,
    )


class LoggingEmailDispatcher:
    """Development/test email provider that emits safe structured logs without PII secrets."""

    provider_name = "logging"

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

    provider_name = "ses"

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
