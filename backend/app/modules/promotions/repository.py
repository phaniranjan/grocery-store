from typing import Protocol
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.models import AuditLogModel
from app.modules.customers.models import CustomerProfileModel
from app.modules.promotions.calculator import normalize_promo_code
from app.modules.promotions.models import PromotionModel, PromotionRedemptionModel


class PromotionRepository(Protocol):
    """Persistence contract for promotional codes and customer redemptions."""

    async def list_promotions(
        self,
        *,
        is_active: bool | None = None,
        code_query: str | None = None,
    ) -> list[PromotionModel]: ...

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

    async def get_customer_profile_by_user_id(
        self,
        user_id: UUID,
    ) -> CustomerProfileModel | None:
        stmt = select(CustomerProfileModel).where(CustomerProfileModel.user_id == user_id)
        return (await self._session.scalars(stmt)).first()

    async def add_audit_log(self, entry: AuditLogModel) -> AuditLogModel:
        self._session.add(entry)
        return entry
