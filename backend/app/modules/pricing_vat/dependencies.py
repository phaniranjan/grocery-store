from fastapi import Request

from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.pricing_vat.service import PricingVatService


def get_pricing_vat_service(request: Request) -> PricingVatService:
    """Build PricingVatService backed by the application's async session factory."""
    session_factory = request.app.state.session_factory
    return PricingVatService(uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory))
