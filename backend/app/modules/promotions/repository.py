from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.money import ZERO_EUR, quantize_eur
from app.modules.audit.models import AuditLogModel
from app.modules.auth.models import UserModel
from app.modules.customers.models import CustomerProfileModel
from app.modules.orders.models import OrderModel
from app.modules.promotions.calculator import _ensure_utc, normalize_promo_code
from app.modules.promotions.models import PromotionModel, PromotionRedemptionModel


@dataclass(frozen=True)
class AdminPromotionRedemptionRow:
    """Hydrated redemption record joined with order and customer details."""

    id: UUID
    promotion_id: UUID
    order_id: UUID
    order_number: str
    order_status: str
    customer_id: UUID
    customer_email: str
    discount_applied_eur: Decimal
    created_at: datetime


class PromotionRepository(Protocol):
    """Persistence contract for promotional codes and customer redemptions."""

    async def list_promotions(
        self,
        *,
        is_active: bool | None = None,
        code_query: str | None = None,
    ) -> list[PromotionModel]: ...

    async def list_active_promotions(self, *, now: datetime) -> list[PromotionModel]: ...

    async def get_promotion_by_id(
        self,
        promotion_id: UUID,
        *,
        for_update: bool = False,
    ) -> PromotionModel | None: ...

    async def get_promotion_by_code(
        self,
        code: str,
        *,
        for_update: bool = False,
    ) -> PromotionModel | None: ...

    async def add_promotion(self, promotion: PromotionModel) -> PromotionModel: ...

    async def count_customer_redemptions(
        self,
        promotion_id: UUID,
        customer_id: UUID,
    ) -> int: ...

    async def list_customer_redemption_counts(
        self,
        *,
        customer_id: UUID,
        promotion_ids: Sequence[UUID],
    ) -> dict[UUID, int]: ...

    async def get_promotion_redemption_summary(self, promotion_id: UUID) -> tuple[int, Decimal]: ...

    async def list_promotion_redemptions(
        self,
        promotion_id: UUID,
        *,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[AdminPromotionRedemptionRow], int, Decimal]: ...

    async def get_customer_profile_by_user_id(
        self,
        user_id: UUID,
    ) -> CustomerProfileModel | None: ...

    async def add_audit_log(self, entry: AuditLogModel) -> AuditLogModel: ...


class SqlAlchemyPromotionRepository:
    """Async SQLAlchemy repository for promotions (never owns commits)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_promotions(
        self,
        *,
        is_active: bool | None = None,
        code_query: str | None = None,
    ) -> list[PromotionModel]:
        stmt = select(PromotionModel).order_by(
            PromotionModel.starts_at.desc(),
            PromotionModel.code.asc(),
        )
        if is_active is not None:
            stmt = stmt.where(PromotionModel.is_active.is_(is_active))
        if code_query:
            normalized = normalize_promo_code(code_query)
            if normalized:
                stmt = stmt.where(func.upper(PromotionModel.code).contains(normalized))
        return list((await self._session.scalars(stmt)).all())

    async def list_active_promotions(self, *, now: datetime) -> list[PromotionModel]:
        now_utc = _ensure_utc(now)
        stmt = (
            select(PromotionModel)
            .where(
                PromotionModel.is_active.is_(True),
                PromotionModel.starts_at <= now_utc,
                PromotionModel.ends_at > now_utc,
                (PromotionModel.max_total_uses.is_(None))
                | (PromotionModel.current_uses < PromotionModel.max_total_uses),
            )
            .order_by(PromotionModel.ends_at.asc(), PromotionModel.code.asc())
        )
        return list((await self._session.scalars(stmt)).all())

    async def get_promotion_by_id(
        self,
        promotion_id: UUID,
        *,
        for_update: bool = False,
    ) -> PromotionModel | None:
        stmt = select(PromotionModel).where(PromotionModel.id == promotion_id)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._session.scalars(stmt)).first()

    async def get_promotion_by_code(
        self,
        code: str,
        *,
        for_update: bool = False,
    ) -> PromotionModel | None:
        normalized = normalize_promo_code(code)
        stmt = select(PromotionModel).where(func.upper(PromotionModel.code) == normalized)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._session.scalars(stmt)).first()

    async def add_promotion(self, promotion: PromotionModel) -> PromotionModel:
        self._session.add(promotion)
        return promotion

    async def count_customer_redemptions(
        self,
        promotion_id: UUID,
        customer_id: UUID,
    ) -> int:
        stmt = select(func.count(PromotionRedemptionModel.id)).where(
            PromotionRedemptionModel.promotion_id == promotion_id,
            PromotionRedemptionModel.customer_id == customer_id,
        )
        count = await self._session.scalar(stmt)
        return int(count or 0)

    async def list_customer_redemption_counts(
        self,
        *,
        customer_id: UUID,
        promotion_ids: Sequence[UUID],
    ) -> dict[UUID, int]:
        if not promotion_ids:
            return {}
        stmt = (
            select(
                PromotionRedemptionModel.promotion_id,
                func.count(PromotionRedemptionModel.id),
            )
            .where(
                PromotionRedemptionModel.customer_id == customer_id,
                PromotionRedemptionModel.promotion_id.in_(list(promotion_ids)),
            )
            .group_by(PromotionRedemptionModel.promotion_id)
        )
        rows = (await self._session.execute(stmt)).all()
        return {row[0]: int(row[1]) for row in rows}

    async def get_promotion_redemption_summary(self, promotion_id: UUID) -> tuple[int, Decimal]:
        stmt = select(
            func.count(PromotionRedemptionModel.id),
            func.coalesce(func.sum(PromotionRedemptionModel.discount_applied_eur), ZERO_EUR),
        ).where(PromotionRedemptionModel.promotion_id == promotion_id)
        row = (await self._session.execute(stmt)).one()
        return int(row[0] or 0), quantize_eur(Decimal(row[1] or ZERO_EUR))

    async def list_promotion_redemptions(
        self,
        promotion_id: UUID,
        *,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[AdminPromotionRedemptionRow], int, Decimal]:
        total, total_discount = await self.get_promotion_redemption_summary(promotion_id)
        stmt = (
            select(
                PromotionRedemptionModel.id,
                PromotionRedemptionModel.promotion_id,
                PromotionRedemptionModel.order_id,
                OrderModel.order_number,
                OrderModel.status,
                PromotionRedemptionModel.customer_id,
                UserModel.email,
                PromotionRedemptionModel.discount_applied_eur,
                PromotionRedemptionModel.created_at,
            )
            .join(OrderModel, OrderModel.id == PromotionRedemptionModel.order_id)
            .join(
                CustomerProfileModel,
                CustomerProfileModel.id == PromotionRedemptionModel.customer_id,
            )
            .join(UserModel, UserModel.id == CustomerProfileModel.user_id)
            .where(PromotionRedemptionModel.promotion_id == promotion_id)
            .order_by(
                PromotionRedemptionModel.created_at.desc(),
                PromotionRedemptionModel.id.desc(),
            )
            .limit(limit)
            .offset(offset)
        )
        rows = (await self._session.execute(stmt)).all()
        items = [
            AdminPromotionRedemptionRow(
                id=row[0],
                promotion_id=row[1],
                order_id=row[2],
                order_number=str(row[3]),
                order_status=str(row[4]),
                customer_id=row[5],
                customer_email=str(row[6]),
                discount_applied_eur=quantize_eur(Decimal(row[7])),
                created_at=_ensure_utc(row[8]),
            )
            for row in rows
        ]
        return items, total, total_discount

    async def get_customer_profile_by_user_id(
        self,
        user_id: UUID,
    ) -> CustomerProfileModel | None:
        stmt = select(CustomerProfileModel).where(CustomerProfileModel.user_id == user_id)
        return (await self._session.scalars(stmt)).first()

    async def add_audit_log(self, entry: AuditLogModel) -> AuditLogModel:
        self._session.add(entry)
        return entry
