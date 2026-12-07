from fastapi import Request

from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.admin_reporting.service import AdminReportingService


def get_admin_reporting_service(request: Request) -> AdminReportingService:
    """Build AdminReportingService backed by the application's async session factory."""
    session_factory = request.app.state.session_factory
    return AdminReportingService(
        uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
    )
