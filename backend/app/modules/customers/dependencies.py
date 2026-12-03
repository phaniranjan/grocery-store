from fastapi import Request

from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.customers.service import CustomerService


def get_customer_service(request: Request) -> CustomerService:
    """Build CustomerService backed by the application's async session factory."""
    session_factory = request.app.state.session_factory
    return CustomerService(uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory))
