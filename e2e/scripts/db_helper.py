"""PostgreSQL inspection and controlled conflict-injection helper for Playwright E2E specs."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg


def _asyncpg_dsn() -> str:
    raw = (
        os.environ.get("E2E_DATABASE_URL")
        or os.environ.get("DATABASE_URL")
        or "postgresql+asyncpg://grocery_user:grocery_dev_password@localhost:5432/grocery_store"
    )
    return raw.replace("postgresql+asyncpg://", "postgresql://", 1)


def _json_default(value: Any) -> Any:
    if isinstance(value, (UUID, Decimal)):
        return str(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    raise TypeError(f"Unsupported type: {type(value)!r}")


async def _inspect_customer(conn: asyncpg.Connection, email: str) -> dict[str, Any]:
    user_row = await conn.fetchrow(
        "SELECT id, email FROM users WHERE lower(email) = lower($1)",
        email,
    )
    empty_result: dict[str, Any] = {
        "found": False,
        "cart_item_count": 0,
        "cart_promo_code": None,
        "orders": [],
        "payments": [],
        "reservations": [],
        "promotion_redemptions": [],
        "idempotency_keys": [],
        "outbox_jobs": [],
        "inventory_movements": [],
        "refunds": [],
        "substitutions": [],
        "delivery_attempts": [],
    }
    if user_row is None:
        return empty_result

    user_id = user_row["id"]
    profile = await conn.fetchrow(
        "SELECT id FROM customer_profiles WHERE user_id = $1",
        user_id,
    )
    if profile is None:
        return {**empty_result, "user_id": user_id}

    customer_id = profile["id"]
    cart = await conn.fetchrow(
        "SELECT id, promo_code FROM carts WHERE customer_id = $1",
        customer_id,
    )
    cart_item_count = 0
    cart_promo_code = None
    if cart is not None:
        cart_promo_code = cart["promo_code"]
        cart_item_count = int(
            await conn.fetchval(
                "SELECT COUNT(*) FROM cart_items WHERE cart_id = $1",
                cart["id"],
            )
            or 0
        )

    order_rows = await conn.fetch(
        """
        SELECT id, order_number, slot_id, promotion_id, fulfilment_type, status, total_amount
        FROM orders
        WHERE customer_id = $1
        ORDER BY created_at ASC
        """,
        customer_id,
    )
    order_ids = [r["id"] for r in order_rows]

    payment_rows = (
        await conn.fetch(
            """
            SELECT id, order_id, stripe_payment_intent_id, status,
                   amount_authorized, amount_captured, amount_refunded
            FROM payments
            WHERE order_id = ANY($1::uuid[])
            ORDER BY created_at ASC
            """,
            order_ids,
        )
        if order_ids
        else []
    )

    reservation_rows = (
        await conn.fetch(
            """
            SELECT sr.id, sr.order_id, sr.product_id, p.sku, sr.qty, sr.status, sr.expires_at
            FROM stock_reservations sr
            JOIN products p ON p.id = sr.product_id
            WHERE sr.order_id = ANY($1::uuid[])
            ORDER BY sr.created_at ASC, p.sku ASC
            """,
            order_ids,
        )
        if order_ids
        else []
    )

    redemption_rows = (
        await conn.fetch(
            """
            SELECT id, promotion_id, order_id, discount_applied_eur
            FROM promotion_redemptions
            WHERE order_id = ANY($1::uuid[])
            ORDER BY created_at ASC
            """,
            order_ids,
        )
        if order_ids
        else []
    )

    idem_rows = await conn.fetch(
        """
        SELECT key, status, response_status, response_body
        FROM idempotency_keys
        WHERE user_id = $1
        ORDER BY created_at ASC
        """,
        user_id,
    )

    order_id_strs = [str(oid) for oid in order_ids]
    outbox_rows = (
        await conn.fetch(
            """
            SELECT id, job_type, dedupe_key, status,
                   payload->>'event' AS event,
                   payload->>'order_id' AS order_id_in_payload
            FROM outbox_jobs
            WHERE payload->>'order_id' = ANY($1::text[])
            ORDER BY next_retry_at ASC, id ASC
            """,
            order_id_strs,
        )
        if order_id_strs
        else []
    )

    refund_rows = (
        await conn.fetch(
            """
            SELECT id, order_id, stripe_refund_id, amount, reason, status
            FROM refunds
            WHERE order_id = ANY($1::uuid[])
            ORDER BY created_at ASC, id ASC
            """,
            order_ids,
        )
        if order_ids
        else []
    )

    substitution_rows = (
        await conn.fetch(
            """
            SELECT sr.id, oi.order_id, sr.order_item_id, sr.original_product_id,
                   sr.substitute_product_id, sr.substitute_name_snapshot, sr.refund_delta_eur
            FROM substitution_records sr
            JOIN order_items oi ON oi.id = sr.order_item_id
            WHERE oi.order_id = ANY($1::uuid[])
            ORDER BY sr.created_at ASC
            """,
            order_ids,
        )
        if order_ids
        else []
    )

    delivery_attempt_rows = (
        await conn.fetch(
            """
            SELECT id, order_id, attempt_number, driver_name, outcome, failure_reason
            FROM delivery_attempts
            WHERE order_id = ANY($1::uuid[])
            ORDER BY attempt_number ASC
            """,
            order_ids,
        )
        if order_ids
        else []
    )

    movement_rows = (
        await conn.fetch(
            """
            SELECT id, product_id, delta_qty, reason, reference_id
            FROM inventory_movements
            WHERE reference_id = ANY($1::uuid[])
            ORDER BY created_at ASC
            """,
            order_ids,
        )
        if order_ids
        else []
    )

    idempotency_keys = []
    for row in idem_rows:
        body = row["response_body"]
        if isinstance(body, str):
            body = json.loads(body)
        order_id_in_body = body.get("order_id") if isinstance(body, dict) else None
        idempotency_keys.append(
            {
                "key": row["key"],
                "status": row["status"],
                "response_status": row["response_status"],
                "order_id_in_body": order_id_in_body,
            }
        )

    return {
        "found": True,
        "user_id": user_id,
        "customer_id": customer_id,
        "cart_item_count": cart_item_count,
        "cart_promo_code": cart_promo_code,
        "orders": [dict(r) for r in order_rows],
        "payments": [dict(r) for r in payment_rows],
        "reservations": [dict(r) for r in reservation_rows],
        "promotion_redemptions": [dict(r) for r in redemption_rows],
        "idempotency_keys": idempotency_keys,
        "outbox_jobs": [dict(r) for r in outbox_rows],
        "inventory_movements": [dict(r) for r in movement_rows],
        "refunds": [dict(r) for r in refund_rows],
        "substitutions": [dict(r) for r in substitution_rows],
        "delivery_attempts": [dict(r) for r in delivery_attempt_rows],
    }


async def _run(action: str, payload: dict[str, Any]) -> dict[str, Any]:
    conn = await asyncpg.connect(_asyncpg_dsn())
    try:
        if action == "inspect_customer":
            return await _inspect_customer(conn, str(payload["email"]))

        if action == "inspect_inventory":
            row = await conn.fetchrow(
                """
                SELECT ii.product_id, p.sku, ii.on_hand_qty, ii.reserved_qty
                FROM inventory_items ii
                JOIN products p ON p.id = ii.product_id
                WHERE p.sku = $1
                """,
                str(payload["sku"]),
            )
            if row is None:
                raise ValueError(f"Unknown SKU: {payload['sku']}")
            return dict(row)

        if action == "set_inventory":
            row = await conn.fetchrow(
                """
                UPDATE inventory_items ii
                SET on_hand_qty = $2::numeric,
                    reserved_qty = $3::numeric,
                    version = version + 1,
                    updated_at = NOW()
                FROM products p
                WHERE p.id = ii.product_id AND p.sku = $1
                RETURNING ii.product_id, p.sku, ii.on_hand_qty, ii.reserved_qty
                """,
                str(payload["sku"]),
                Decimal(str(payload["on_hand_qty"])),
                Decimal(str(payload["reserved_qty"])),
            )
            if row is None:
                raise ValueError(f"Unknown SKU: {payload['sku']}")
            return dict(row)

        if action == "inspect_slot":
            row = await conn.fetchrow(
                """
                SELECT id, slot_type, max_orders, reserved_count, is_blocked
                FROM fulfilment_slots
                WHERE id = $1::uuid
                """,
                UUID(str(payload["slot_id"])),
            )
            if row is None:
                raise ValueError(f"Unknown slot_id: {payload['slot_id']}")
            return dict(row)

        if action == "set_slot_reserved_count":
            row = await conn.fetchrow(
                """
                UPDATE fulfilment_slots
                SET reserved_count = $2
                WHERE id = $1::uuid
                RETURNING id, slot_type, max_orders, reserved_count, is_blocked
                """,
                UUID(str(payload["slot_id"])),
                int(payload["reserved_count"]),
            )
            if row is None:
                raise ValueError(f"Unknown slot_id: {payload['slot_id']}")
            return dict(row)

        if action == "inspect_promo":
            row = await conn.fetchrow(
                """
                SELECT id, code, current_uses, max_total_uses
                FROM promotions
                WHERE code = $1
                """,
                str(payload["code"]),
            )
            if row is None:
                raise ValueError(f"Unknown promo code: {payload['code']}")
            return dict(row)

        raise ValueError(f"Unsupported action: {action}")
    finally:
        await conn.close()


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit("Usage: db_helper.py <action> <json_payload>")
    action = sys.argv[1]
    payload = json.loads(sys.argv[2])
    result = asyncio.run(_run(action, payload))
    print(json.dumps(result, default=_json_default))


if __name__ == "__main__":
    main()
