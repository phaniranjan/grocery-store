import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import UUID

import pytest
from app.config import Settings
from app.core.exceptions import ConflictError, InvalidOrderStateTransitionError
from app.core.security import UserRole
from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.delivery.schemas import (
    DeliveryCompleteRequest,
    DeliveryCompletionOutcome,
    DeliveryDispatchRequest,
)
from app.modules.delivery.service import DeliveryService
from app.modules.orders.models import DeliveryFulfilmentStatus, OrderStatus
from app.modules.orders.schemas import (
    AdminOrderStatusTransitionRequest,
    OrderItemPickAction,
    OrderItemPickRequest,
)
from app.modules.orders.service import OrdersService
from sqlalchemy import text

from tests.integration.test_orders_postgres import (
    _checkout_and_confirm,
    _PostgresOrdersGateway,
    _seed_postgres_world,
)
from tests.integration.test_payments_postgres import _run_alembic


@pytest.fixture
async def delivery_migrated_db() -> AsyncIterator[Settings]:
    """Reset and upgrade PostgreSQL 16 schema cleanly for delivery integration tests."""
    _run_alembic("downgrade", "base")
    _run_alembic("upgrade", "head")
    try:
        yield Settings(stripe_webhook_secret="whsec_pg_delivery_secret")
    finally:
        _run_alembic("downgrade", "base")


async def _prepare_packed_delivery_order(
    *,
    session_factory: object,
    gw: _PostgresOrdersGateway,
    cust_user_id: UUID,
    picker_user_id: UUID,
    slot_id: UUID,
    addr_id: UUID,
    now: datetime,
    idem_key: str,
) -> UUID:
    from typing import Any, cast

    sf = cast(Any, session_factory)
    order_id = await _checkout_and_confirm(
        session_factory=sf,
        gw=gw,
        cust_user_id=cust_user_id,
        slot_id=slot_id,
        addr_id=addr_id,
        now=now,
        idem_key=idem_key,
    )
    orders_svc = OrdersService(
        uow_factory=lambda: SqlAlchemyUnitOfWork(sf),
        payment_gateway=gw,
        now_fn=lambda: now,
    )
    picking = await orders_svc.transition_order_status(
        order_id,
        AdminOrderStatusTransitionRequest(to_status=OrderStatus.PICKING),
        actor_user_id=picker_user_id,
        actor_role=UserRole.PICKER_STAFF.value,
    )
    for item in picking.items:
        await orders_svc.pick_order_item(
            order_id,
            item.id,
            OrderItemPickRequest(action=OrderItemPickAction.PICKED),
            actor_user_id=picker_user_id,
            actor_role=UserRole.PICKER_STAFF.value,
        )
    packed = await orders_svc.transition_order_status(
        order_id,
        AdminOrderStatusTransitionRequest(to_status=OrderStatus.PACKED),
        actor_user_id=picker_user_id,
        actor_role=UserRole.PICKER_STAFF.value,
    )
    assert packed.status == OrderStatus.PACKED
    return order_id


@pytest.mark.integration
async def test_postgres_delivery_manifest_dispatch_retry_and_concurrency(
    delivery_migrated_db: Settings,
) -> None:
    from app.core.database import create_db_engine, create_session_factory

    engine = create_db_engine(delivery_migrated_db)
    session_factory = create_session_factory(engine)
    now = datetime.now(UTC)
    gw = _PostgresOrdersGateway()

    try:
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            ids = await _seed_postgres_world(uow.session, now)
            await uow.commit()

        delivery_svc = DeliveryService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            now_fn=lambda: now,
        )

        # 1. Full flow: pick -> pack -> manifest -> concurrent dispatch -> fail -> retry -> deliver
        order_id = await _prepare_packed_delivery_order(
            session_factory=session_factory,
            gw=gw,
            cust_user_id=ids["cust_user_id"],
            picker_user_id=ids["picker_user_id"],
            slot_id=ids["slot_id"],
            addr_id=ids["addr_id"],
            now=now,
            idem_key="pg-deliv-k1",
        )

        manifest = await delivery_svc.get_manifest(slot_id=ids["slot_id"])
        assert manifest.total == 1
        assert manifest.items[0].order_id == order_id
        assert manifest.items[0].eircode == "D02XY12"
        assert manifest.items[0].delivery_status == DeliveryFulfilmentStatus.PENDING

        # Concurrent dispatch race on PACKED order: strictly one wins!
        dispatch_results = await asyncio.gather(
            delivery_svc.dispatch_order(
                order_id,
                DeliveryDispatchRequest(driver_name="Driver One"),
                actor_user_id=ids["picker_user_id"],
                actor_role=UserRole.PICKER_STAFF.value,
            ),
            delivery_svc.dispatch_order(
                order_id,
                DeliveryDispatchRequest(driver_name="Driver Two"),
                actor_user_id=ids["picker_user_id"],
                actor_role=UserRole.PICKER_STAFF.value,
            ),
            return_exceptions=True,
        )
        ok_dispatches = [r for r in dispatch_results if not isinstance(r, BaseException)]
        err_dispatches = [r for r in dispatch_results if isinstance(r, BaseException)]
        assert len(ok_dispatches) == 1
        assert len(err_dispatches) == 1
        assert isinstance(err_dispatches[0], InvalidOrderStateTransitionError)

        # Failed attempt -> delivery status becomes FAILED while order remains OUT_FOR_DELIVERY
        failed = await delivery_svc.complete_order(
            order_id,
            DeliveryCompleteRequest(
                outcome=DeliveryCompletionOutcome.FAILED,
                reason="Gate locked",
            ),
            actor_user_id=ids["picker_user_id"],
            actor_role=UserRole.PICKER_STAFF.value,
        )
        assert failed.status == OrderStatus.OUT_FOR_DELIVERY
        assert failed.delivery_fulfilment is not None
        assert failed.delivery_fulfilment.status == DeliveryFulfilmentStatus.FAILED

        # Re-dispatch after failure -> concurrent completion race
        await delivery_svc.dispatch_order(
            order_id,
            DeliveryDispatchRequest(driver_name="Driver Retry"),
            actor_user_id=ids["picker_user_id"],
            actor_role=UserRole.PICKER_STAFF.value,
        )
        complete_results = await asyncio.gather(
            delivery_svc.complete_order(
                order_id,
                DeliveryCompleteRequest(outcome=DeliveryCompletionOutcome.DELIVERED),
                actor_user_id=ids["picker_user_id"],
                actor_role=UserRole.PICKER_STAFF.value,
            ),
            delivery_svc.complete_order(
                order_id,
                DeliveryCompleteRequest(
                    outcome=DeliveryCompletionOutcome.FAILED,
                    reason="Race attempt",
                ),
                actor_user_id=ids["picker_user_id"],
                actor_role=UserRole.PICKER_STAFF.value,
            ),
            return_exceptions=True,
        )
        ok_complete = [r for r in complete_results if not isinstance(r, BaseException)]
        err_complete = [r for r in complete_results if isinstance(r, BaseException)]
        assert len(ok_complete) == 1
        assert len(err_complete) == 1
        assert isinstance(err_complete[0], (InvalidOrderStateTransitionError, ConflictError))

        final_order = await delivery_svc._load_order_detail(order_id)
        if final_order.status != OrderStatus.DELIVERED:
            await delivery_svc.dispatch_order(
                order_id,
                DeliveryDispatchRequest(driver_name="Final Driver"),
                actor_user_id=ids["picker_user_id"],
                actor_role=UserRole.PICKER_STAFF.value,
            )
            final_order = await delivery_svc.complete_order(
                order_id,
                DeliveryCompleteRequest(outcome=DeliveryCompletionOutcome.DELIVERED),
                actor_user_id=ids["picker_user_id"],
                actor_role=UserRole.PICKER_STAFF.value,
            )
        assert final_order.status == OrderStatus.DELIVERED
        assert final_order.delivery_fulfilment is not None
        assert final_order.delivery_fulfilment.status == DeliveryFulfilmentStatus.DELIVERED
        assert len(final_order.delivery_fulfilment.attempts) >= 2
        assert final_order.delivery_fulfilment.attempts[0].attempt_number == 1
        assert final_order.delivery_fulfilment.attempts[0].failure_reason == "Gate locked"
        assert final_order.delivery_fulfilment.attempts[-1].outcome.value == "DELIVERED"

        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            attempt_count = await uow.session.scalar(
                text("SELECT count(*) FROM delivery_attempts WHERE order_id = :oid"),
                {"oid": order_id},
            )
            assert attempt_count == len(final_order.delivery_fulfilment.attempts)
            outbox_events = list(
                (
                    await uow.session.scalars(
                        text("SELECT dedupe_key FROM outbox_jobs ORDER BY created_at ASC")
                    )
                ).all()
            )
            assert any(k.startswith(f"order_out_for_delivery:{order_id}:") for k in outbox_events)
            assert any(k.startswith(f"delivery_failed:{order_id}:") for k in outbox_events)
            assert f"order_delivered:{order_id}" in outbox_events
    finally:
        await engine.dispose()
