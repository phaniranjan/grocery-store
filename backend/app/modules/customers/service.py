from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, NotFoundError
from app.core.uow import UnitOfWork
from app.modules.audit.models import AuditLogModel, normalize_ip_for_inet
from app.modules.audit.repository import AuditLogRepository, SqlAlchemyAuditLogRepository
from app.modules.auth.models import UserModel
from app.modules.auth.repository import AuthRepository, SqlAlchemyAuthRepository
from app.modules.customers.models import (
    CustomerAddressModel,
    CustomerProfileModel,
    SubstitutionPreference,
)
from app.modules.customers.repository import (
    CustomerProfileRepository,
    SqlAlchemyCustomerProfileRepository,
)
from app.modules.customers.schemas import (
    CreateCustomerAddressRequest,
    CustomerAddressResponse,
    CustomerProfileResponse,
    UpdateCustomerAddressRequest,
    UpdateCustomerProfileRequest,
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _to_profile_response(
    user: UserModel,
    profile: CustomerProfileModel,
) -> CustomerProfileResponse:
    return CustomerProfileResponse(
        id=profile.id,
        user_id=profile.user_id,
        email=user.email,
        first_name=profile.first_name,
        last_name=profile.last_name,
        phone=profile.phone,
        default_substitution_pref=SubstitutionPreference(profile.default_substitution_pref),
        marketing_opt_in=profile.marketing_opt_in,
        anonymized_at=profile.anonymized_at,
        created_at=profile.created_at,
        updated_at=profile.updated_at,
    )


class CustomerService:
    """Domain service for customer profile, delivery addresses, and GDPR anonymization."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        customer_repo_factory: Callable[
            [Any], CustomerProfileRepository
        ] = SqlAlchemyCustomerProfileRepository,
        auth_repo_factory: Callable[[Any], AuthRepository] = SqlAlchemyAuthRepository,
        audit_repo_factory: Callable[[Any], AuditLogRepository] = SqlAlchemyAuditLogRepository,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._customer_repo_factory = customer_repo_factory
        self._auth_repo_factory = auth_repo_factory
        self._audit_repo_factory = audit_repo_factory
        self._clock = clock

    async def _require_customer_context(
        self,
        customer_repo: CustomerProfileRepository,
        auth_repo: AuthRepository,
        user_id: UUID,
        *,
        for_update: bool = False,
    ) -> tuple[UserModel, CustomerProfileModel]:
        user = await auth_repo.get_user_by_id(user_id, for_update=for_update)
        profile = await customer_repo.get_by_user_id(user_id, for_update=for_update)
        if user is None or profile is None or profile.anonymized_at is not None:
            raise NotFoundError(
                "Customer profile not found",
                code="CUSTOMER_PROFILE_NOT_FOUND",
            )
        return user, profile

    async def get_my_profile(self, user_id: UUID) -> CustomerProfileResponse:
        """Return the authenticated customer's profile combined with account email."""
        async with self._uow_factory() as uow:
            customer_repo = self._customer_repo_factory(uow.session)
            auth_repo = self._auth_repo_factory(uow.session)
            user, profile = await self._require_customer_context(customer_repo, auth_repo, user_id)
            return _to_profile_response(user, profile)

    async def update_my_profile(
        self,
        user_id: UUID,
        payload: UpdateCustomerProfileRequest,
        *,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> CustomerProfileResponse:
        """Apply partial updates to the authenticated customer's profile."""
        now = self._clock()
        async with self._uow_factory() as uow:
            customer_repo = self._customer_repo_factory(uow.session)
            auth_repo = self._auth_repo_factory(uow.session)
            user, profile = await self._require_customer_context(
                customer_repo, auth_repo, user_id, for_update=True
            )

            prev_marketing = profile.marketing_opt_in
            if payload.first_name is not None:
                profile.first_name = payload.first_name
            if payload.last_name is not None:
                profile.last_name = payload.last_name
            if payload.phone is not None:
                profile.phone = payload.phone
            if payload.default_substitution_pref is not None:
                profile.default_substitution_pref = payload.default_substitution_pref.value
            if payload.marketing_opt_in is not None:
                profile.marketing_opt_in = payload.marketing_opt_in
            profile.updated_at = now

            if payload.marketing_opt_in is not None and isinstance(uow.session, AsyncSession):
                from app.modules.notifications.models import MarketingConsentHistoryModel
                from app.modules.notifications.repository import (
                    SqlAlchemyCustomerNotificationRepository,
                )

                nrepo = SqlAlchemyCustomerNotificationRepository(uow.session)
                pref = await nrepo.ensure_preference(
                    profile.id,
                    now=now,
                    default_marketing_consent=bool(prev_marketing),
                    for_update=True,
                )
                consent_changed = pref.marketing_email_consent != payload.marketing_opt_in
                if consent_changed:
                    pref.marketing_email_consent = payload.marketing_opt_in
                    pref.marketing_consent_source = "PROFILE_UPDATE"
                    pref.updated_at = now
                    if payload.marketing_opt_in:
                        pref.marketing_consent_granted_at = now
                    else:
                        pref.marketing_consent_withdrawn_at = now
                    await nrepo.add_consent_history(
                        MarketingConsentHistoryModel(
                            id=uuid4(),
                            customer_id=profile.id,
                            consent_granted=payload.marketing_opt_in,
                            source="PROFILE_UPDATE",
                            actor_user_id=user_id,
                            ip_address=normalize_ip_for_inet(ip_address),
                            request_id=request_id[:64] if request_id else None,
                            recorded_at=now,
                        )
                    )
                    audit_repo = self._audit_repo_factory(uow.session)
                    await audit_repo.add_entry(
                        AuditLogModel(
                            id=uuid4(),
                            actor_user_id=user_id,
                            actor_role="CUSTOMER",
                            action="MARKETING_CONSENT_UPDATED",
                            entity_type="customer_notification_preference",
                            entity_id=pref.id,
                            before_state={"marketing_email_consent": prev_marketing},
                            after_state={
                                "marketing_email_consent": payload.marketing_opt_in,
                                "marketing_consent_source": "PROFILE_UPDATE",
                            },
                            ip_address=normalize_ip_for_inet(ip_address),
                            request_id=request_id[:64] if request_id else None,
                            created_at=now,
                        )
                    )

            await uow.commit()
            return _to_profile_response(user, profile)

    async def list_addresses(self, user_id: UUID) -> list[CustomerAddressResponse]:
        """List saved delivery addresses for the authenticated customer (default first)."""
        async with self._uow_factory() as uow:
            customer_repo = self._customer_repo_factory(uow.session)
            auth_repo = self._auth_repo_factory(uow.session)
            _, profile = await self._require_customer_context(customer_repo, auth_repo, user_id)
            addresses = await customer_repo.list_addresses(profile.id)
            return [CustomerAddressResponse.model_validate(addr) for addr in addresses]

    async def create_address(
        self,
        user_id: UUID,
        payload: CreateCustomerAddressRequest,
    ) -> CustomerAddressResponse:
        """Create a validated Irish delivery address and maintain default-address uniqueness."""
        now = self._clock()
        async with self._uow_factory() as uow:
            customer_repo = self._customer_repo_factory(uow.session)
            auth_repo = self._auth_repo_factory(uow.session)
            _, profile = await self._require_customer_context(
                customer_repo, auth_repo, user_id, for_update=True
            )

            if payload.is_default:
                await customer_repo.clear_default_address(profile.id)

            address = CustomerAddressModel(
                id=uuid4(),
                customer_id=profile.id,
                label=payload.label,
                line_1=payload.line_1,
                line_2=payload.line_2,
                city=payload.city,
                county=payload.county,
                eircode=payload.eircode,
                delivery_notes=payload.delivery_notes,
                is_default=payload.is_default,
                created_at=now,
            )
            created = await customer_repo.add_address(address)
            await uow.commit()
            return CustomerAddressResponse.model_validate(created)

    async def update_address(
        self,
        user_id: UUID,
        address_id: UUID,
        payload: UpdateCustomerAddressRequest,
    ) -> CustomerAddressResponse:
        """Partially update a saved address owned by the authenticated customer."""
        async with self._uow_factory() as uow:
            customer_repo = self._customer_repo_factory(uow.session)
            auth_repo = self._auth_repo_factory(uow.session)
            _, profile = await self._require_customer_context(
                customer_repo, auth_repo, user_id, for_update=True
            )
            address = await customer_repo.get_address_by_id(
                address_id, customer_id=profile.id, for_update=True
            )
            if address is None:
                raise NotFoundError(
                    "Delivery address not found",
                    code="ADDRESS_NOT_FOUND",
                )

            if payload.is_default is True and not address.is_default:
                await customer_repo.clear_default_address(profile.id)

            if payload.label is not None:
                address.label = payload.label
            if payload.line_1 is not None:
                address.line_1 = payload.line_1
            if "line_2" in payload.model_fields_set:
                address.line_2 = payload.line_2
            if payload.city is not None:
                address.city = payload.city
            if payload.county is not None:
                address.county = payload.county
            if payload.eircode is not None:
                address.eircode = payload.eircode
            if "delivery_notes" in payload.model_fields_set:
                address.delivery_notes = payload.delivery_notes
            if payload.is_default is not None:
                address.is_default = payload.is_default

            await uow.commit()
            return CustomerAddressResponse.model_validate(address)

    async def delete_address(self, user_id: UUID, address_id: UUID) -> None:
        """Delete a saved address owned by the authenticated customer."""
        async with self._uow_factory() as uow:
            customer_repo = self._customer_repo_factory(uow.session)
            auth_repo = self._auth_repo_factory(uow.session)
            _, profile = await self._require_customer_context(
                customer_repo, auth_repo, user_id, for_update=True
            )
            address = await customer_repo.get_address_by_id(
                address_id, customer_id=profile.id, for_update=True
            )
            if address is None:
                raise NotFoundError(
                    "Delivery address not found",
                    code="ADDRESS_NOT_FOUND",
                )

            await customer_repo.delete_address(address)
            await uow.commit()

    async def delete_my_account(
        self,
        *,
        user_id: UUID,
        ip_address: str | None,
        request_id: str | None,
    ) -> None:
        """Anonymize customer PII, purge addresses/tokens, and record an audit trail."""
        now = self._clock()
        async with self._uow_factory() as uow:
            customer_repo = self._customer_repo_factory(uow.session)
            auth_repo = self._auth_repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            user, profile = await self._require_customer_context(
                customer_repo, auth_repo, user_id, for_update=True
            )
            if await customer_repo.has_active_orders(profile.id):
                raise ConflictError(
                    "Cannot delete account while active orders are in progress",
                    code="ACTIVE_ORDERS_EXIST",
                )

            before_state: dict[str, Any] = {
                "is_active": user.is_active,
                "marketing_opt_in": profile.marketing_opt_in,
                "anonymized_at": None,
            }

            user.email = f"deleted_{user.id}@anonymized.local"
            user.is_active = False
            user.updated_at = now

            profile.first_name = "[REDACTED]"
            profile.last_name = "[REDACTED]"
            profile.phone = "[REDACTED]"
            profile.marketing_opt_in = False
            profile.anonymized_at = now
            profile.updated_at = now

            deleted_addresses = await customer_repo.delete_all_addresses(profile.id)
            masked_deliveries = await customer_repo.mask_delivery_fulfilments_pii(
                profile.id,
                masked_at=now,
            )
            await auth_repo.revoke_all_user_refresh_tokens(user.id, revoked_at=now)
            await customer_repo.delete_user_device_tokens(user.id)

            if isinstance(uow.session, AsyncSession):
                from sqlalchemy import or_, select

                from app.modules.notifications.models import (
                    MarketingConsentHistoryModel,
                    NotificationDeliveryAttemptModel,
                    NotificationModel,
                    OutboxJobModel,
                )
                from app.modules.notifications.repository import (
                    SqlAlchemyCustomerNotificationRepository,
                )

                # Flush anonymized_at before updating marketing_consent_history so the
                # append-only trigger permits GDPR erasure of IP/actor/request metadata.
                await uow.session.flush()

                nrepo = SqlAlchemyCustomerNotificationRepository(uow.session)
                pref = await nrepo.ensure_preference(
                    profile.id,
                    now=now,
                    default_marketing_consent=bool(before_state["marketing_opt_in"]),
                    for_update=True,
                )
                pref.transactional_email_enabled = False
                if pref.marketing_email_consent:
                    await nrepo.add_consent_history(
                        MarketingConsentHistoryModel(
                            id=uuid4(),
                            customer_id=profile.id,
                            consent_granted=False,
                            source="GDPR_ANONYMIZATION",
                            actor_user_id=None,
                            ip_address=None,
                            request_id=None,
                            recorded_at=now,
                        )
                    )
                    pref.marketing_consent_withdrawn_at = now
                    pref.marketing_consent_source = "GDPR_ANONYMIZATION"
                pref.marketing_email_consent = False
                pref.updated_at = now

                # Preserve immutable consent evidence while erasing IP/actor/request metadata.
                await uow.session.execute(
                    update(MarketingConsentHistoryModel)
                    .where(MarketingConsentHistoryModel.customer_id == profile.id)
                    .values(
                        ip_address=None,
                        actor_user_id=None,
                        request_id=None,
                    )
                )

                notif_ids_subq = select(NotificationModel.id).where(
                    or_(
                        NotificationModel.customer_id == profile.id,
                        NotificationModel.user_id == user.id,
                    )
                )
                await uow.session.execute(
                    update(NotificationDeliveryAttemptModel)
                    .where(NotificationDeliveryAttemptModel.notification_id.in_(notif_ids_subq))
                    .values(error_message=None)
                )
                await uow.session.execute(
                    update(NotificationModel)
                    .where(
                        or_(
                            NotificationModel.customer_id == profile.id,
                            NotificationModel.user_id == user.id,
                        )
                    )
                    .values(
                        user_id=None,
                        recipient_domain=None,
                        subject="[REDACTED]",
                        summary="[REDACTED]",
                        last_error=None,
                        updated_at=now,
                    )
                )

                outbox_stmt = (
                    select(OutboxJobModel)
                    .where(
                        or_(
                            OutboxJobModel.payload["customer_id"].astext == str(profile.id),
                            OutboxJobModel.payload["user_id"].astext == str(user.id),
                        )
                    )
                    .with_for_update()
                )
                outbox_jobs = list((await uow.session.scalars(outbox_stmt)).all())
                pii_payload_keys = (
                    "email",
                    "to_email",
                    "encrypted_reset_token",
                    "pickup_code",
                    "fcm_tokens",
                    "driver_name",
                    "reason",
                    "resolution_note",
                    "subject",
                    "body",
                    "summary",
                )
                for job in outbox_jobs:
                    cleaned_payload = dict(job.payload)
                    for key in pii_payload_keys:
                        cleaned_payload.pop(key, None)
                    job.payload = cleaned_payload
                    job.last_error = None

            await audit_repo.add_entry(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=user.id,
                    actor_role=user.role,
                    action="CUSTOMER_GDPR_ANONYMIZED",
                    entity_type="customer_profile",
                    entity_id=profile.id,
                    before_state=before_state,
                    after_state={
                        "is_active": False,
                        "marketing_opt_in": False,
                        "anonymized_at": now.isoformat(),
                        "deleted_addresses_count": deleted_addresses,
                        "masked_delivery_fulfilments_count": masked_deliveries,
                    },
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id,
                    created_at=now,
                )
            )
            await uow.commit()
