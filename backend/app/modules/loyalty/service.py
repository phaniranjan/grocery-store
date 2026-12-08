from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    ConflictError,
    IdempotencyConflictError,
    NotFoundError,
    ValidationDomainError,
)
from app.core.money import ZERO_EUR, quantize_eur
from app.core.uow import UnitOfWork
from app.modules.audit.models import AuditLogModel
from app.modules.auth.models import UserModel
from app.modules.catalogue.service import normalize_ip_for_inet
from app.modules.customers.models import CustomerProfileModel
from app.modules.loyalty.calculator import (
    calculate_earned_points,
    calculate_incremental_earn_reversal,
    calculate_order_qualifying_merchandise,
)
from app.modules.loyalty.models import (
    LoyaltyAccountModel,
    LoyaltyConfigModel,
    LoyaltyTransactionModel,
    LoyaltyTransactionType,
)
from app.modules.loyalty.repository import LoyaltyRepository, SqlAlchemyLoyaltyRepository
from app.modules.loyalty.schemas import (
    AdminLoyaltyAdjustmentRequest,
    AdminLoyaltyCustomerDetailResponse,
    AdminLoyaltyCustomerListResponse,
    AdminLoyaltyCustomerSummaryResponse,
    LoyaltyAccountSummaryResponse,
    LoyaltyConfigResponse,
    LoyaltyConfigUpdateRequest,
    LoyaltyTransactionListResponse,
    LoyaltyTransactionResponse,
)
from app.modules.orders.models import (
    OrderItemModel,
    OrderModel,
    OrderStatus,
    SubstitutionRecordModel,
)
from app.modules.payments.models import RefundModel, RefundStatus


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _normalize_idempotency_key(raw_key: str | None) -> str:
    if raw_key is None or not raw_key.strip():
        raise ValidationDomainError(
            "Idempotency-Key header is required.",
            code="MISSING_IDEMPOTENCY_KEY",
        )
    cleaned = raw_key.strip()
    if len(cleaned) > 128:
        raise ValidationDomainError(
            "Idempotency-Key header cannot exceed 128 characters.",
            code="INVALID_IDEMPOTENCY_KEY",
        )
    return cleaned


def _to_config_response(config: LoyaltyConfigModel) -> LoyaltyConfigResponse:
    return LoyaltyConfigResponse(
        is_enabled=config.is_enabled,
        earn_points_per_eur=quantize_eur(config.earn_points_per_eur),
        redeem_points_per_eur=config.redeem_points_per_eur,
        min_redeem_points=config.min_redeem_points,
        max_redeem_pct_of_merchandise=config.max_redeem_pct_of_merchandise,
        updated_by_user_id=config.updated_by_user_id,
        updated_at=config.updated_at,
    )


def _to_transaction_response(txn: LoyaltyTransactionModel) -> LoyaltyTransactionResponse:
    return LoyaltyTransactionResponse(
        id=txn.id,
        transaction_type=LoyaltyTransactionType(txn.transaction_type),
        points_delta=txn.points_delta,
        balance_after=txn.balance_after,
        qualifying_amount_eur=(
            quantize_eur(txn.qualifying_amount_eur)
            if txn.qualifying_amount_eur is not None
            else None
        ),
        order_id=txn.order_id,
        refund_id=txn.refund_id,
        actor_user_id=txn.actor_user_id,
        reason=txn.reason,
        created_at=txn.created_at,
    )


def _to_customer_summary(
    profile: CustomerProfileModel,
    user: UserModel,
    account: LoyaltyAccountModel | None,
) -> AdminLoyaltyCustomerSummaryResponse:
    balance = account.points_balance if account is not None else 0
    return AdminLoyaltyCustomerSummaryResponse(
        customer_id=profile.id,
        email=user.email,
        first_name=profile.first_name,
        last_name=profile.last_name,
        points_balance=balance,
        redeemable_points=max(0, balance),
        lifetime_points_earned=account.lifetime_points_earned if account is not None else 0,
        lifetime_points_redeemed=account.lifetime_points_redeemed if account is not None else 0,
        updated_at=account.updated_at if account is not None else None,
    )


async def reserve_checkout_loyalty_in_tx(
    session: AsyncSession,
    *,
    customer_id: UUID,
    points_to_redeem: int,
    now: datetime,
) -> tuple[LoyaltyAccountModel, LoyaltyConfigModel] | None:
    """Lock the customer's loyalty wallet FOR UPDATE before order insert and validate rules."""
    if points_to_redeem <= 0:
        return None

    repo = SqlAlchemyLoyaltyRepository(session)
    config = await repo.ensure_config(now=now)
    if not config.is_enabled:
        raise ValidationDomainError(
            "Loyalty points redemption is currently disabled.",
            code="LOYALTY_PROGRAM_DISABLED",
        )
    account = await repo.ensure_account(customer_id, now=now, for_update=True)
    if account.points_balance < points_to_redeem:
        raise ValidationDomainError(
            "Requested loyalty points exceed your available balance.",
            code="INSUFFICIENT_LOYALTY_POINTS",
        )
    return (account, config)


async def record_checkout_loyalty_debit_in_tx(
    session: AsyncSession,
    *,
    account: LoyaltyAccountModel,
    order_id: UUID,
    order_number: str,
    points_to_redeem: int,
    discount_eur: Decimal,
    now: datetime,
) -> LoyaltyTransactionModel | None:
    """Deduct redeemed points and append an immutable REDEEM entry after order flush."""
    if points_to_redeem <= 0:
        return None

    repo = SqlAlchemyLoyaltyRepository(session)
    existing = await repo.get_order_transaction_by_type(
        order_id, LoyaltyTransactionType.REDEEM, for_update=True
    )
    if existing is not None:
        return existing

    if account.points_balance < points_to_redeem:
        raise ValidationDomainError(
            "Requested loyalty points exceed your available balance.",
            code="INSUFFICIENT_LOYALTY_POINTS",
        )

    account.points_balance -= points_to_redeem
    account.lifetime_points_redeemed += points_to_redeem
    account.version = (account.version or 1) + 1
    account.updated_at = now

    txn = LoyaltyTransactionModel(
        id=uuid4(),
        account_id=account.id,
        customer_id=account.customer_id,
        transaction_type=LoyaltyTransactionType.REDEEM.value,
        points_delta=-points_to_redeem,
        balance_after=account.points_balance,
        qualifying_amount_eur=quantize_eur(discount_eur),
        order_id=order_id,
        reason=f"Redeemed {points_to_redeem} points on order {order_number}",
        created_at=now,
    )
    await repo.add_transaction(txn)
    return txn


async def restore_redeemed_points_on_cancel_in_tx(
    session: AsyncSession,
    *,
    order: OrderModel,
    reason: str,
    actor_user_id: UUID | None,
    now: datetime,
) -> LoyaltyTransactionModel | None:
    """Idempotently restore redeemed points when an order cancels prior to fulfilment."""
    if order.loyalty_points_redeemed <= 0:
        return None

    repo = SqlAlchemyLoyaltyRepository(session)
    redeem_txn = await repo.get_order_transaction_by_type(order.id, LoyaltyTransactionType.REDEEM)
    if redeem_txn is None:
        return None

    existing_restore = await repo.get_order_transaction_by_type(
        order.id, LoyaltyTransactionType.REDEEM_RESTORE, for_update=True
    )
    if existing_restore is not None:
        return None

    account = await repo.ensure_account(order.customer_id, now=now, for_update=True)
    restore_points = order.loyalty_points_redeemed
    account.points_balance += restore_points
    account.lifetime_points_redeemed = max(0, account.lifetime_points_redeemed - restore_points)
    account.version = (account.version or 1) + 1
    account.updated_at = now

    txn = LoyaltyTransactionModel(
        id=uuid4(),
        account_id=account.id,
        customer_id=order.customer_id,
        transaction_type=LoyaltyTransactionType.REDEEM_RESTORE.value,
        points_delta=restore_points,
        balance_after=account.points_balance,
        qualifying_amount_eur=quantize_eur(order.loyalty_discount_amount),
        order_id=order.id,
        actor_user_id=actor_user_id,
        reason=reason,
        created_at=now,
    )
    await repo.add_transaction(txn)
    return txn


async def award_points_for_completed_order_in_tx(
    session: AsyncSession,
    *,
    order: OrderModel,
    now: datetime,
    items: Sequence[OrderItemModel] | None = None,
    substitutions: Sequence[SubstitutionRecordModel] | None = None,
) -> LoyaltyTransactionModel | None:
    """Credit EARN points once when an order reaches DELIVERED or COLLECTED."""
    if order.status not in (OrderStatus.DELIVERED.value, OrderStatus.COLLECTED.value):
        return None

    repo = SqlAlchemyLoyaltyRepository(session)
    existing_earn = await repo.get_order_transaction_by_type(
        order.id, LoyaltyTransactionType.EARN, for_update=True
    )
    if existing_earn is not None:
        return None

    config = await repo.ensure_config(now=now)
    if not config.is_enabled:
        return None

    resolved_items = (
        list(items)
        if items is not None
        else list(
            (
                await session.scalars(
                    select(OrderItemModel).where(OrderItemModel.order_id == order.id)
                )
            ).all()
        )
    )
    resolved_subs = (
        list(substitutions)
        if substitutions is not None
        else list(
            (
                await session.scalars(
                    select(SubstitutionRecordModel)
                    .join(
                        OrderItemModel, SubstitutionRecordModel.order_item_id == OrderItemModel.id
                    )
                    .where(OrderItemModel.order_id == order.id)
                )
            ).all()
        )
    )

    qualifying_merch_eur = calculate_order_qualifying_merchandise(
        order=order,
        items=resolved_items,
        substitutions=resolved_subs,
    )
    earned_points = calculate_earned_points(qualifying_merch_eur, config.earn_points_per_eur)
    if earned_points <= 0:
        return None

    account = await repo.ensure_account(order.customer_id, now=now, for_update=True)
    account.points_balance += earned_points
    account.lifetime_points_earned += earned_points
    account.version = (account.version or 1) + 1
    account.updated_at = now

    txn = LoyaltyTransactionModel(
        id=uuid4(),
        account_id=account.id,
        customer_id=order.customer_id,
        transaction_type=LoyaltyTransactionType.EARN.value,
        points_delta=earned_points,
        balance_after=account.points_balance,
        qualifying_amount_eur=qualifying_merch_eur,
        order_id=order.id,
        reason=f"Earned {earned_points} points on completed order {order.order_number}",
        created_at=now,
    )
    await repo.add_transaction(txn)
    return txn


async def reverse_earned_points_on_refund_in_tx(
    session: AsyncSession,
    *,
    order: OrderModel,
    refund: RefundModel,
    now: datetime,
) -> LoyaltyTransactionModel | None:
    """Idempotently reverse earned points proportionally for a committed post-completion refund."""
    if refund.status != RefundStatus.SUCCEEDED.value:
        return None
    if refund.reason == "PICKING_ADJUSTMENT":
        return None

    repo = SqlAlchemyLoyaltyRepository(session)
    # Serialize full reversal calculation and ledger update at the order level, following the
    # global lock order: orders -> payments/refunds -> loyalty_transactions -> loyalty_accounts.
    locked_order = await repo.get_order_for_update(order.id)
    active_order = locked_order if locked_order is not None else order

    existing_reversal = await repo.get_earn_reversal_by_refund_id(refund.id, for_update=True)
    if existing_reversal is not None:
        return None

    earn_txn = await repo.get_order_transaction_by_type(
        active_order.id, LoyaltyTransactionType.EARN, for_update=True
    )
    if earn_txn is None or earn_txn.points_delta <= 0 or earn_txn.qualifying_amount_eur is None:
        return None

    payment = await repo.get_payment_for_order(active_order.id, for_update=True)
    if payment is None:
        return None

    succeeded_refunds = await repo.list_succeeded_refunds_for_order(
        active_order.id, for_update=True
    )
    picking_refunds_eur = quantize_eur(
        sum(
            (r.amount for r in succeeded_refunds if r.reason == "PICKING_ADJUSTMENT"),
            start=ZERO_EUR,
        )
    )
    non_picking_refunds = [r for r in succeeded_refunds if r.reason != "PICKING_ADJUSTMENT"]
    if refund.id not in {r.id for r in non_picking_refunds}:
        non_picking_refunds.append(refund)

    cumulative_non_picking_eur = quantize_eur(
        sum((r.amount for r in non_picking_refunds), start=ZERO_EUR)
    )
    net_paid_at_completion_eur = max(
        ZERO_EUR,
        quantize_eur(quantize_eur(payment.amount_captured) - picking_refunds_eur),
    )

    # Re-read cumulative prior reversals after obtaining the order serialization lock.
    prior_reversals = await repo.list_earn_reversals_for_order(active_order.id, for_update=True)
    already_reversed_points = sum(abs(txn.points_delta) for txn in prior_reversals)
    remaining_reversible_points = max(0, earn_txn.points_delta - already_reversed_points)
    if remaining_reversible_points <= 0:
        return None

    # Check if every non-picking succeeded refund has explicit itemized lines without deposits
    refund_req_items = await repo.list_refund_requests_by_refund_ids(
        [r.id for r in non_picking_refunds]
    )
    cumulative_item_merch_eur: Decimal | None = None
    if len(refund_req_items) == len(non_picking_refunds) and non_picking_refunds:
        order_item_ids = sorted(
            {item.order_item_id for items_list in refund_req_items.values() for item in items_list}
        )
        order_items_map = await repo.list_order_items_by_ids(order_item_ids)
        total_item_merch = ZERO_EUR
        all_mapped = True
        for r in non_picking_refunds:
            rr_items = refund_req_items.get(r.id, [])
            if not rr_items:
                all_mapped = False
                break
            rr_sum = quantize_eur(
                sum(
                    (
                        (
                            it.approved_amount
                            if it.approved_amount is not None
                            else it.requested_amount
                        )
                        for it in rr_items
                    ),
                    start=ZERO_EUR,
                )
            )
            scale = (r.amount / rr_sum) if rr_sum > ZERO_EUR else Decimal("1")
            for rr_it in rr_items:
                oi = order_items_map.get(rr_it.order_item_id)
                if oi is None or oi.line_total <= ZERO_EUR:
                    all_mapped = False
                    break
                orig_disc_merch = max(ZERO_EUR, quantize_eur(oi.line_total - oi.deposit_amount))
                item_amt = (
                    rr_it.approved_amount
                    if rr_it.approved_amount is not None
                    else rr_it.requested_amount
                )
                scaled_amt = quantize_eur(item_amt * scale)
                total_item_merch += quantize_eur((scaled_amt * orig_disc_merch) / oi.line_total)
            if not all_mapped:
                break
        if all_mapped:
            cumulative_item_merch_eur = quantize_eur(total_item_merch)

    points_to_reverse, reversed_qualifying_eur = calculate_incremental_earn_reversal(
        earned_points=earn_txn.points_delta,
        qualifying_order_merchandise_eur=quantize_eur(earn_txn.qualifying_amount_eur),
        net_paid_at_completion_eur=net_paid_at_completion_eur,
        already_reversed_points=already_reversed_points,
        cumulative_non_picking_refunds_eur=cumulative_non_picking_eur,
        cumulative_item_merchandise_refunded_eur=cumulative_item_merch_eur,
    )
    points_to_reverse = min(points_to_reverse, remaining_reversible_points)
    if points_to_reverse <= 0:
        return None

    account = await repo.ensure_account(active_order.customer_id, now=now, for_update=True)
    account.points_balance -= points_to_reverse
    account.version = (account.version or 1) + 1
    account.updated_at = now

    txn = LoyaltyTransactionModel(
        id=uuid4(),
        account_id=account.id,
        customer_id=active_order.customer_id,
        transaction_type=LoyaltyTransactionType.EARN_REVERSAL.value,
        points_delta=-points_to_reverse,
        balance_after=account.points_balance,
        qualifying_amount_eur=reversed_qualifying_eur,
        order_id=active_order.id,
        refund_id=refund.id,
        reason=(
            f"Reversed {points_to_reverse} points for refund {refund.amount:.2f} "
            f"on order {active_order.order_number}"
        ),
        created_at=now,
    )
    await repo.add_transaction(txn)
    return txn


_LOYALTY_CONFIG_AUDIT_ENTITY_ID = UUID("00000000-0000-0000-0000-000000000001")


class LoyaltyService:
    """Customer loyalty account queries and Store Manager+ rules & ledger operations."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        repo_factory: Callable[[AsyncSession], LoyaltyRepository] = SqlAlchemyLoyaltyRepository,
        now_fn: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo_factory = repo_factory
        self._now_fn = now_fn

    async def get_customer_account(self, user_id: UUID) -> LoyaltyAccountSummaryResponse:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            profile = await repo.get_customer_profile_by_user_id(user_id)
            if profile is None or profile.anonymized_at is not None:
                raise NotFoundError(
                    "Customer profile not found.", code="CUSTOMER_PROFILE_NOT_FOUND"
                )
            config = await repo.ensure_config(now=now)
            account = await repo.ensure_account(profile.id, now=now)
            await uow.commit()
            redeemable = max(0, account.points_balance)
            estimated_eur = quantize_eur(
                Decimal(redeemable) / Decimal(config.redeem_points_per_eur)
            )
            return LoyaltyAccountSummaryResponse(
                customer_id=profile.id,
                points_balance=account.points_balance,
                redeemable_points=redeemable,
                estimated_redeemable_eur=estimated_eur,
                lifetime_points_earned=account.lifetime_points_earned,
                lifetime_points_redeemed=account.lifetime_points_redeemed,
                config=_to_config_response(config),
            )

    async def list_customer_transactions(
        self,
        user_id: UUID,
        *,
        transaction_type: LoyaltyTransactionType | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> LoyaltyTransactionListResponse:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            profile = await repo.get_customer_profile_by_user_id(user_id)
            if profile is None or profile.anonymized_at is not None:
                raise NotFoundError(
                    "Customer profile not found.", code="CUSTOMER_PROFILE_NOT_FOUND"
                )
            txns, total = await repo.list_transactions_for_customer(
                profile.id,
                transaction_type=transaction_type,
                limit=limit,
                offset=offset,
            )
            return LoyaltyTransactionListResponse(
                items=[_to_transaction_response(txn) for txn in txns],
                total=total,
                limit=limit,
                offset=offset,
            )

    async def get_admin_config(self) -> LoyaltyConfigResponse:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            config = await repo.ensure_config(now=now)
            await uow.commit()
            return _to_config_response(config)

    async def update_admin_config(
        self,
        payload: LoyaltyConfigUpdateRequest,
        *,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> LoyaltyConfigResponse:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            config = await repo.ensure_config(now=now, for_update=True)
            before_state = {
                "is_enabled": config.is_enabled,
                "earn_points_per_eur": str(config.earn_points_per_eur),
                "redeem_points_per_eur": config.redeem_points_per_eur,
                "min_redeem_points": config.min_redeem_points,
                "max_redeem_pct_of_merchandise": config.max_redeem_pct_of_merchandise,
            }
            if payload.is_enabled is not None:
                config.is_enabled = payload.is_enabled
            if payload.earn_points_per_eur is not None:
                config.earn_points_per_eur = quantize_eur(payload.earn_points_per_eur)
            if payload.redeem_points_per_eur is not None:
                config.redeem_points_per_eur = payload.redeem_points_per_eur
            if payload.min_redeem_points is not None:
                config.min_redeem_points = payload.min_redeem_points
            if payload.max_redeem_pct_of_merchandise is not None:
                config.max_redeem_pct_of_merchandise = payload.max_redeem_pct_of_merchandise
            config.updated_by_user_id = actor_user_id
            config.updated_at = now

            after_state = {
                "is_enabled": config.is_enabled,
                "earn_points_per_eur": str(config.earn_points_per_eur),
                "redeem_points_per_eur": config.redeem_points_per_eur,
                "min_redeem_points": config.min_redeem_points,
                "max_redeem_pct_of_merchandise": config.max_redeem_pct_of_merchandise,
            }
            await repo.add_audit_log(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    action="LOYALTY_CONFIG_UPDATED",
                    entity_type="loyalty_program_config",
                    entity_id=_LOYALTY_CONFIG_AUDIT_ENTITY_ID,
                    before_state=before_state,
                    after_state=after_state,
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id[:64] if request_id else None,
                    created_at=now,
                )
            )
            await uow.commit()
            return _to_config_response(config)

    async def list_admin_customers(
        self,
        *,
        query: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> AdminLoyaltyCustomerListResponse:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            rows, total = await repo.list_admin_customer_wallets(
                query=query,
                limit=limit,
                offset=offset,
            )
            return AdminLoyaltyCustomerListResponse(
                items=[_to_customer_summary(p, u, a) for p, u, a in rows],
                total=total,
                limit=limit,
                offset=offset,
            )

    async def get_admin_customer_detail(
        self,
        customer_id: UUID,
        *,
        limit: int = 20,
        offset: int = 0,
    ) -> AdminLoyaltyCustomerDetailResponse:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            profile = await repo.get_customer_profile_by_id(customer_id)
            if profile is None or profile.anonymized_at is not None:
                raise NotFoundError(
                    "Customer profile not found.", code="CUSTOMER_PROFILE_NOT_FOUND"
                )
            user = await repo.get_user_by_id(profile.user_id)
            if user is None:
                raise NotFoundError("Customer user not found.", code="CUSTOMER_PROFILE_NOT_FOUND")
            account = await repo.ensure_account(profile.id, now=now)
            txns, total = await repo.list_transactions_for_customer(
                profile.id,
                limit=limit,
                offset=offset,
            )
            await uow.commit()
            return AdminLoyaltyCustomerDetailResponse(
                customer=_to_customer_summary(profile, user, account),
                transactions=[_to_transaction_response(txn) for txn in txns],
                total_transactions=total,
                limit=limit,
                offset=offset,
            )

    async def create_admin_adjustment(
        self,
        customer_id: UUID,
        payload: AdminLoyaltyAdjustmentRequest,
        *,
        idempotency_key: str | None,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> LoyaltyTransactionResponse:
        cleaned_key = _normalize_idempotency_key(idempotency_key)
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            profile = await repo.get_customer_profile_by_id(customer_id)
            if profile is None or profile.anonymized_at is not None:
                raise NotFoundError(
                    "Customer profile not found.", code="CUSTOMER_PROFILE_NOT_FOUND"
                )

            existing = await repo.get_admin_adjustment_by_idempotency(customer_id, cleaned_key)
            if existing is not None:
                if (
                    existing.points_delta != payload.points_delta
                    or existing.reason != payload.reason
                ):
                    raise IdempotencyConflictError()
                return _to_transaction_response(existing)

            account = await repo.ensure_account(customer_id, now=now, for_update=True)
            before_balance = account.points_balance
            new_balance = before_balance + payload.points_delta
            if new_balance < 0 and payload.points_delta < 0:
                raise ConflictError(
                    "Manual debit cannot reduce loyalty balance below zero.",
                    code="INSUFFICIENT_LOYALTY_POINTS",
                )

            account.points_balance = new_balance
            account.version = (account.version or 1) + 1
            account.updated_at = now

            txn = LoyaltyTransactionModel(
                id=uuid4(),
                account_id=account.id,
                customer_id=customer_id,
                transaction_type=LoyaltyTransactionType.ADMIN_ADJUSTMENT.value,
                points_delta=payload.points_delta,
                balance_after=new_balance,
                idempotency_key=cleaned_key,
                actor_user_id=actor_user_id,
                reason=payload.reason,
                created_at=now,
            )
            await repo.add_transaction(txn)
            await repo.add_audit_log(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    action="LOYALTY_ADMIN_ADJUSTMENT",
                    entity_type="loyalty_account",
                    entity_id=account.id,
                    before_state={"points_balance": before_balance},
                    after_state={
                        "points_balance": new_balance,
                        "points_delta": payload.points_delta,
                        "reason": payload.reason,
                        "idempotency_key": cleaned_key,
                    },
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id[:64] if request_id else None,
                    created_at=now,
                )
            )
            await uow.commit()
            return _to_transaction_response(txn)
