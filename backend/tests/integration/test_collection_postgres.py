import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from app.config import Settings
from app.core.exceptions import InvalidOrderStateTransitionError, ValidationDomainError
from app.core.money import to_stripe_cents
from app.core.security import UserRole
from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.checkout.gateway import StripePaymentIntentSnapshot
from app.modules.checkout.schemas import CheckoutConfirmRequest
from app.modules.checkout.service import CheckoutService
from app.modules.collection.schemas import CollectionHandoverRequest, CollectionReadyRequest
from app.modules.collection.service import CollectionService
from app.modules.orders.models import CollectionFulfilmentStatus, OrderStatus
from app.modules.orders.schemas import (
    AdminOrderStatusTransitionRequest,
    OrderItemPickAction,
    OrderItemPickRequest,
)
from app.modules.orders.service import OrdersService
from app.modules.payments.repository import SqlAlchemyPaymentWebhookRepository
from app.modules.payments.transitions import confirm_pending_order_payment
from app.modules.slots.models import FulfilmentType
from sqlalchemy import text

from tests.integration.test_orders_postgres import _PostgresOrdersGateway, _seed_postgres_world
from tests.integration.test_payments_postgres import _run_alembic


@pytest.fixture
async def collection_migrated_db() -> AsyncIterator[Settings]:
    """Reset and upgrade PostgreSQL 16 schema cleanly for collection integration tests."""
    _run_alembic("downgrade", "base")
    _run_alembic("upgrade", "head")
    try:
        yield Settings(stripe_webhook_secret="whsec_pg_collection_secret")
    finally:
        _run_alembic("downgrade", "base")


@pytest.mark.integration
async def test_postgres_collection_staging_handover_and_concurrency(
    collection_migrated_db: Settings,
) -> None:
    from app.core.database import create_db_engine, create_session_factory

    engine = create_db_engine(collection_migrated_db)
    session_factory = create_session_factory(engine)
    now = datetime.now(UTC)
    gw = _PostgresOrdersGateway()

    try:
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            ids = await _seed_postgres_world(uow.session, now)
            coll_slot_id = uuid4()
            await uow.session.execute(
                text(
                    "INSERT INTO fulfilment_slots "
                    "(id, slot_type, slot_date, starts_at, ends_at, cutoff_at, "
                    "max_orders, reserved_count) "
                    "VALUES (:sid, 'COLLECTION', :sdate, :starts, :ends, :cutoff, 10, 0)"
                ),
                {
                    "sid": coll_slot_id,
                    "sdate": (now + timedelta(days=1)).date(),
                    "starts": now + timedelta(days=1, hours=2),
                    "ends": now + timedelta(days=1, hours=4),
                    "cutoff": now + timedelta(hours=8),
                },
            )
            await uow.commit()

        checkout_svc = CheckoutService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            payment_gateway=gw,
            now_fn=lambda: now,
        )
        orders_svc = OrdersService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            payment_gateway=gw,
            now_fn=lambda: now,
        )
        collection_svc = CollectionService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            now_fn=lambda: now,
        )

        # 1. Confirm collection order -> pickup_code generated automatically
        resp = await checkout_svc.confirm_checkout(
            ids["cust_user_id"],
            CheckoutConfirmRequest(fulfilment_type=FulfilmentType.COLLECTION, slot_id=coll_slot_id),
            idempotency_key="pg-coll-k1",
        )
        assert resp.pickup_code is not None and len(resp.pickup_code) == 6
        gw.intents[resp.payment_intent_id] = StripePaymentIntentSnapshot(
            payment_intent_id=resp.payment_intent_id,
            status="succeeded",
            amount_cents=to_stripe_cents(resp.total_amount),
            currency="EUR",
            order_id_metadata=str(resp.order_id),
        )
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            repo = SqlAlchemyPaymentWebhookRepository(uow.session)
            await confirm_pending_order_payment(
                repo,
                order_id=resp.order_id,
                payment_intent_id=resp.payment_intent_id,
                now=now,
                history_reason="PG collection payment confirmed",
                amount_captured_eur=resp.total_amount,
            )
            await uow.commit()

        # 2. Pick & pack order
        picking = await orders_svc.transition_order_status(
            resp.order_id,
            AdminOrderStatusTransitionRequest(to_status=OrderStatus.PICKING),
            actor_user_id=ids["picker_user_id"],
            actor_role=UserRole.PICKER_STAFF.value,
        )
        for item in picking.items:
            await orders_svc.pick_order_item(
                resp.order_id,
                item.id,
                OrderItemPickRequest(action=OrderItemPickAction.PICKED),
                actor_user_id=ids["picker_user_id"],
                actor_role=UserRole.PICKER_STAFF.value,
            )
        await orders_svc.transition_order_status(
            resp.order_id,
            AdminOrderStatusTransitionRequest(to_status=OrderStatus.PACKED),
            actor_user_id=ids["picker_user_id"],
            actor_role=UserRole.PICKER_STAFF.value,
        )

        # 3. Verify pickup_code is active before collection & queue lookup finds it
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            repo_check: Any = SqlAlchemyPaymentWebhookRepository(uow.session)
            assert await repo_check.is_active_pickup_code(resp.pickup_code) is True

        queue = await collection_svc.list_collections(
            slot_id=coll_slot_id,
            pickup_code=resp.pickup_code.lower(),
        )
        assert queue.total == 1
        assert queue.items[0].order_id == resp.order_id
        assert queue.items[0].collection_status == CollectionFulfilmentStatus.STAGING

        # 4. Stage READY_FOR_COLLECTION
        ready = await collection_svc.mark_ready(
            resp.order_id,
            CollectionReadyRequest(staging_zone="Chiller A", note="Top shelf"),
            actor_user_id=ids["picker_user_id"],
            actor_role=UserRole.PICKER_STAFF.value,
        )
        assert ready.status == OrderStatus.READY_FOR_COLLECTION
        assert ready.collection_fulfilment is not None
        assert ready.collection_fulfilment.staging_zone == "Chiller A"

        # 5. Wrong pickup_code rejected
        with pytest.raises(ValidationDomainError) as bad_exc:
            await collection_svc.collect_order(
                resp.order_id,
                CollectionHandoverRequest(pickup_code="ZZZZZZ"),
                actor_user_id=ids["picker_user_id"],
                actor_role=UserRole.PICKER_STAFF.value,
            )
        assert bad_exc.value.code == "INVALID_PICKUP_CODE"

        # 6. Concurrent handover race: strictly one succeeds, duplicate raises 409!
        handover_results = await asyncio.gather(
            collection_svc.collect_order(
                resp.order_id,
                CollectionHandoverRequest(pickup_code=resp.pickup_code),
                actor_user_id=ids["picker_user_id"],
                actor_role=UserRole.PICKER_STAFF.value,
            ),
            collection_svc.collect_order(
                resp.order_id,
                CollectionHandoverRequest(pickup_code=resp.pickup_code),
                actor_user_id=ids["picker_user_id"],
                actor_role=UserRole.PICKER_STAFF.value,
            ),
            return_exceptions=True,
        )
        ok_handovers = [r for r in handover_results if not isinstance(r, BaseException)]
        err_handovers = [r for r in handover_results if isinstance(r, BaseException)]
        assert len(ok_handovers) == 1
        assert len(err_handovers) == 1
        assert isinstance(err_handovers[0], InvalidOrderStateTransitionError)

        # 7. Verify pickup_code released after COLLECTED & outbox jobs emitted
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            repo_after: Any = SqlAlchemyPaymentWebhookRepository(uow.session)
            assert await repo_after.is_active_pickup_code(resp.pickup_code) is False
            outbox_keys = list(
                (
                    await uow.session.scalars(
                        text("SELECT dedupe_key FROM outbox_jobs ORDER BY created_at ASC")
                    )
                ).all()
            )
            assert f"order_ready_for_collection:{resp.order_id}" in outbox_keys
            assert f"order_collected:{resp.order_id}" in outbox_keys
    finally:
        await engine.dispose()
