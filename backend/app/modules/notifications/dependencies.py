from fastapi import Request

from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.notifications.service import (
    CustomerNotificationService,
    DeviceNotificationService,
)


def get_device_notification_service(request: Request) -> DeviceNotificationService:
    """Build DeviceNotificationService wired to application session factory."""
    session_factory = request.app.state.session_factory
    return DeviceNotificationService(
        uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
    )


def get_customer_notification_service(request: Request) -> CustomerNotificationService:
    """Build CustomerNotificationService wired to application session factory."""
    session_factory = request.app.state.session_factory
    return CustomerNotificationService(
        uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
    )
