from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.core.money import quantize_eur
from app.core.security import UserRole
from app.core.uow import UnitOfWork
from app.modules.audit.models import AuditLogModel
from app.modules.cart.repository import CartRepository, SqlAlchemyCartRepository
from app.modules.catalogue.service import normalize_ip_for_inet
from app.modules.promotions.calculator import (
    _ensure_utc,
    compute_promotion_lifecycle_status,
    evaluate_promotion_eligibility,
)
from app.modules.promotions.models import (
    DiscountType,
    PromotionLifecycleStatus,
    PromotionModel,
)
from app.modules.promotions.repository import PromotionRepository, SqlAlchemyPromotionRepository
from app.modules.promotions.schemas import (
    ActivePromotionsListResponse,
    ActivePromotionSummaryResponse,
    AdminPromotionDetailResponse,
    AdminPromotionListResponse,
    AdminPromotionRedemptionItemResponse,
    AdminPromotionRedemptionListResponse,
    PromotionCreateRequest,
    PromotionResponse,
    PromotionUpdateRequest,
    PromoValidateRequest,
    PromoValidationResponse,
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _to_promotion_response(promo: PromotionModel, *, now: datetime) -> PromotionResponse:
    return PromotionResponse(
        id=promo.id,
        code=promo.code,
        discount_type=DiscountType(promo.discount_type),
        discount_value=promo.discount_value,
        min_order_eur=promo.min_order_eur,
        max_discount_eur=promo.max_discount_eur,
        max_total_uses=promo.max_total_uses,
        max_uses_per_customer=promo.max_uses_per_customer,
        current_uses=promo.current_uses,
        starts_at=_ensure_utc(promo.starts_at),
        ends_at=_ensure_utc(promo.ends_at),
        is_active=promo.is_active,
        lifecycle_status=compute_promotion_lifecycle_status(promo, now=now),
    )


def _promotion_audit_snapshot(promo: PromotionModel) -> dict[str, Any]:
    return {
        "id": str(promo.id),
        "code": promo.code,
        "discount_type": promo.discount_type,
        "discount_value": str(promo.discount_value),
        "min_order_eur": str(promo.min_order_eur),
        "max_discount_eur": (
            str(promo.max_discount_eur) if promo.max_discount_eur is not None else None
        ),
        "max_total_uses": promo.max_total_uses,
        "max_uses_per_customer": promo.max_uses_per_customer,
        "current_uses": promo.current_uses,
        "starts_at": _ensure_utc(promo.starts_at).isoformat(),
        "ends_at": _ensure_utc(promo.ends_at).isoformat(),
        "is_active": promo.is_active,
    }


class PromotionService:
    """Application service for promotion lifecycle management and customer code validation."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        repo_factory: Callable[[AsyncSession], PromotionRepository] = SqlAlchemyPromotionRepository,
        cart_repo_factory: Callable[[AsyncSession], CartRepository] = SqlAlchemyCartRepository,
        now_fn: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo_factory = repo_factory
        self._cart_repo_factory = cart_repo_factory
        self._now_fn = now_fn

    async def list_promotions(
        self,
        *,
        is_active: bool | None = None,
        lifecycle_status: PromotionLifecycleStatus | None = None,
        code_query: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> AdminPromotionListResponse:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            promos = await repo.list_promotions(is_active=is_active, code_query=code_query)
            responses = [_to_promotion_response(promo, now=now) for promo in promos]
            if lifecycle_status is not None:
                responses = [r for r in responses if r.lifecycle_status == lifecycle_status]
            total = len(responses)
            return AdminPromotionListResponse(
                items=responses[offset : offset + limit],
                total=total,
                limit=limit,
                offset=offset,
            )

    async def get_admin_promotion_detail(self, promotion_id: UUID) -> AdminPromotionDetailResponse:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            promo = await repo.get_promotion_by_id(promotion_id)
            if promo is None:
                raise NotFoundError("Promotion not found.", code="PROMO_NOT_FOUND")
            redemption_count, total_discount = await repo.get_promotion_redemption_summary(
                promotion_id
            )
            return AdminPromotionDetailResponse(
                promotion=_to_promotion_response(promo, now=now),
                redemption_count=redemption_count,
                total_discount_granted_eur=total_discount,
            )

    async def list_admin_promotion_redemptions(
        self,
        promotion_id: UUID,
        *,
        limit: int = 20,
        offset: int = 0,
    ) -> AdminPromotionRedemptionListResponse:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            promo = await repo.get_promotion_by_id(promotion_id)
            if promo is None:
                raise NotFoundError("Promotion not found.", code="PROMO_NOT_FOUND")
            rows, total, total_discount = await repo.list_promotion_redemptions(
                promotion_id, limit=limit, offset=offset
            )
            return AdminPromotionRedemptionListResponse(
                items=[
                    AdminPromotionRedemptionItemResponse(
                        id=row.id,
                        promotion_id=row.promotion_id,
                        order_id=row.order_id,
                        order_number=row.order_number,
                        order_status=row.order_status,
                        customer_id=row.customer_id,
                        customer_email=row.customer_email,
                        discount_applied_eur=row.discount_applied_eur,
                        created_at=row.created_at,
                    )
                    for row in rows
                ],
                total=total,
                limit=limit,
                offset=offset,
                total_discount_granted_eur=total_discount,
            )

    async def list_active_promotions_for_customer(
        self,
        *,
        user_id: UUID | None,
    ) -> ActivePromotionsListResponse:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            promos = await repo.list_active_promotions(now=now)
            counts_by_promo: dict[UUID, int] | None = None
            if user_id is not None and promos:
                profile = await repo.get_customer_profile_by_user_id(user_id)
                if profile is not None:
                    counts_by_promo = await repo.list_customer_redemption_counts(
                        customer_id=profile.id,
                        promotion_ids=[p.id for p in promos],
                    )
                else:
                    counts_by_promo = {}

            items: list[ActivePromotionSummaryResponse] = []
            for promo in promos:
                if counts_by_promo is not None:
                    used = counts_by_promo.get(promo.id, 0)
                    remaining = max(0, promo.max_uses_per_customer - used)
                    eligible = remaining > 0
                else:
                    used = None
                    remaining = None
                    eligible = True
                items.append(
                    ActivePromotionSummaryResponse(
                        id=promo.id,
                        code=promo.code,
                        discount_type=DiscountType(promo.discount_type),
                        discount_value=promo.discount_value,
                        min_order_eur=promo.min_order_eur,
                        max_discount_eur=promo.max_discount_eur,
                        ends_at=_ensure_utc(promo.ends_at),
                        max_uses_per_customer=promo.max_uses_per_customer,
                        customer_redemptions_used=used,
                        remaining_uses_for_customer=remaining,
                        eligible_for_customer=eligible,
                    )
                )
            return ActivePromotionsListResponse(items=items, total=len(items))

    async def create_promotion(
        self,
        payload: PromotionCreateRequest,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None,
        request_id: str | None,
    ) -> PromotionResponse:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            existing = await repo.get_promotion_by_code(payload.code)
            if existing is not None:
                raise ConflictError(
                    f"Promotion code '{payload.code}' already exists.",
                    code="PROMO_CODE_CONFLICT",
                )

            promo = PromotionModel(
                id=uuid4(),
                code=payload.code,
                discount_type=payload.discount_type.value,
                discount_value=payload.discount_value,
                min_order_eur=payload.min_order_eur,
                max_discount_eur=payload.max_discount_eur,
                max_total_uses=payload.max_total_uses,
                max_uses_per_customer=payload.max_uses_per_customer,
                current_uses=0,
                starts_at=payload.starts_at,
                ends_at=payload.ends_at,
                is_active=payload.is_active,
            )
            await repo.add_promotion(promo)
            await repo.add_audit_log(
                AuditLogModel(
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="PROMOTION_CREATED",
                    entity_type="promotion",
                    entity_id=promo.id,
                    before_state=None,
                    after_state=_promotion_audit_snapshot(promo),
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id,
                )
            )
            try:
                await uow.commit()
            except IntegrityError as exc:
                await uow.rollback()
                error_text = str(exc).lower()
                if "uq_promotions_code" in error_text or "duplicate key" in error_text:
                    raise ConflictError(
                        f"Promotion code '{payload.code}' already exists.",
                        code="PROMO_CODE_CONFLICT",
                    ) from exc
                raise
            return _to_promotion_response(promo, now=self._now_fn())

    async def update_promotion(
        self,
        promotion_id: UUID,
        payload: PromotionUpdateRequest,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None,
        request_id: str | None,
    ) -> PromotionResponse:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            promo = await repo.get_promotion_by_id(promotion_id, for_update=True)
            if promo is None:
                raise NotFoundError("Promotion not found.", code="PROMO_NOT_FOUND")

            before_state = _promotion_audit_snapshot(promo)
            fields = payload.model_fields_set

            next_type = (
                payload.discount_type.value
                if "discount_type" in fields and payload.discount_type is not None
                else promo.discount_type
            )
            next_value = (
                payload.discount_value
                if "discount_value" in fields and payload.discount_value is not None
                else promo.discount_value
            )
            if DiscountType(next_type) == DiscountType.PERCENTAGE and next_value > Decimal(
                "100.00"
            ):
                raise ValidationDomainError(
                    "Percentage discount_value cannot exceed 100.00.",
                    code="INVALID_PROMOTION_VALUE",
                )

            next_starts = (
                payload.starts_at
                if "starts_at" in fields and payload.starts_at is not None
                else _ensure_utc(promo.starts_at)
            )
            next_ends = (
                payload.ends_at
                if "ends_at" in fields and payload.ends_at is not None
                else _ensure_utc(promo.ends_at)
            )
            if next_ends <= next_starts:
                raise ValidationDomainError(
                    "ends_at must be strictly later than starts_at.",
                    code="INVALID_PROMOTION_WINDOW",
                )

            promo.discount_type = next_type
            promo.discount_value = next_value
            promo.starts_at = next_starts
            promo.ends_at = next_ends
            if "min_order_eur" in fields and payload.min_order_eur is not None:
                promo.min_order_eur = payload.min_order_eur
            if "max_discount_eur" in fields:
                promo.max_discount_eur = payload.max_discount_eur
            if "max_total_uses" in fields:
                if (
                    payload.max_total_uses is not None
                    and payload.max_total_uses < promo.current_uses
                ):
                    raise ValidationDomainError(
                        f"max_total_uses ({payload.max_total_uses}) cannot be lower than "
                        f"current_uses ({promo.current_uses}).",
                        code="INVALID_PROMOTION_LIMIT",
                    )
                promo.max_total_uses = payload.max_total_uses
            if "max_uses_per_customer" in fields and payload.max_uses_per_customer is not None:
                promo.max_uses_per_customer = payload.max_uses_per_customer
            if "is_active" in fields and payload.is_active is not None:
                promo.is_active = payload.is_active

            await repo.add_audit_log(
                AuditLogModel(
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="PROMOTION_UPDATED",
                    entity_type="promotion",
                    entity_id=promo.id,
                    before_state=before_state,
                    after_state=_promotion_audit_snapshot(promo),
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id,
                )
            )
            await uow.commit()
            return _to_promotion_response(promo, now=self._now_fn())

    async def validate_promotion_for_user(
        self,
        user_id: UUID,
        payload: PromoValidateRequest,
    ) -> PromoValidationResponse:
        """Evaluate promo eligibility strictly from the customer's persisted cart rows.

        Cart/validation checks are advisory and do not reserve a redemption or increment
        `promotions.current_uses`. Checkout must lock the `promotions` row with
        `SELECT ... FOR UPDATE`, revalidate global and per-customer limits, insert
        `promotion_redemptions`, and increment `current_uses` atomically with order creation.
        """
        async with self._uow_factory() as uow:
            promo_repo = self._repo_factory(uow.session)
            profile = await promo_repo.get_customer_profile_by_user_id(user_id)
            if profile is None:
                raise NotFoundError(
                    "Customer profile not found.", code="CUSTOMER_PROFILE_NOT_FOUND"
                )

            cart_repo = self._cart_repo_factory(uow.session)
            cart = await cart_repo.get_cart_by_customer_id(profile.id, for_update=False)
            if cart is None:
                line_grosses: list[Decimal] = []
            else:
                rows = await cart_repo.list_cart_items_hydrated(cart.id, for_update=False)
                line_grosses = [
                    quantize_eur(quantize_eur(product.unit_price_incl_vat) * cart_item.quantity)
                    for cart_item, product, _, _, _ in rows
                ]

            promo = await promo_repo.get_promotion_by_code(payload.code)
            redemptions = (
                await promo_repo.count_customer_redemptions(promo.id, profile.id)
                if promo is not None
                else 0
            )
            evaluation = evaluate_promotion_eligibility(
                promo=promo,
                requested_code=payload.code,
                line_merchandise_grosses=line_grosses,
                customer_redemptions=redemptions,
                now=self._now_fn(),
            )
            return PromoValidationResponse(
                valid=evaluation.eligible,
                code=evaluation.code,
                reason_code=evaluation.reason_code,
                message=evaluation.message,
                redemption_advisory=True,
                discount_type=evaluation.discount_type,
                discount_value=evaluation.discount_value,
                merchandise_subtotal_incl_vat=evaluation.merchandise_subtotal_incl_vat,
                discount_amount=evaluation.discount_amount,
                line_allocations=evaluation.line_allocations,
                discounted_subtotal_incl_vat=evaluation.discounted_subtotal_incl_vat,
            )
