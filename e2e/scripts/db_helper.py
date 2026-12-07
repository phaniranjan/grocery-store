"""PostgreSQL inspection and controlled conflict-injection helper for Playwright E2E specs."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID, uuid4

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
        "order_items": [],
        "payments": [],
        "reservations": [],
        "promotion_redemptions": [],
        "idempotency_keys": [],
        "outbox_jobs": [],
        "inventory_movements": [],
        "refunds": [],
        "substitutions": [],
        "delivery_attempts": [],
        "audit_logs": [],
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
        SELECT id, order_number, slot_id, promotion_id, fulfilment_type, status,
               subtotal_incl_vat, discount_amount, delivery_fee_incl_vat,
               delivery_fee_vat, deposit_total, vat_total, total_amount
        FROM orders
        WHERE customer_id = $1
        ORDER BY created_at ASC
        """,
        customer_id,
    )
    order_ids = [r["id"] for r in order_rows]

    order_item_rows = (
        await conn.fetch(
            """
            SELECT id, order_id, product_id, sku_snapshot, pricing_unit,
                   ordered_qty, picked_qty, unit_price_incl_vat,
                   discount_allocated, vat_rate, vat_amount, deposit_amount,
                   line_total, pick_status
            FROM order_items
            WHERE order_id = ANY($1::uuid[])
            ORDER BY sku_snapshot ASC, id ASC
            """,
            order_ids,
        )
        if order_ids
        else []
    )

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
            SELECT id, order_id, stripe_refund_id, amount, reason, status,
                   locked_by, lease_expires_at, initiated_by_user_id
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

    audit_rows = (
        await conn.fetch(
            """
            SELECT id, action, entity_type, entity_id, after_state, created_at
            FROM audit_logs
            WHERE entity_id = ANY($1::uuid[])
            ORDER BY created_at ASC, id ASC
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

    parsed_audits = []
    for row in audit_rows:
        item = dict(row)
        if isinstance(item.get("after_state"), str):
            item["after_state"] = json.loads(item["after_state"])
        parsed_audits.append(item)

    return {
        "found": True,
        "user_id": user_id,
        "customer_id": customer_id,
        "cart_item_count": cart_item_count,
        "cart_promo_code": cart_promo_code,
        "orders": [dict(r) for r in order_rows],
        "order_items": [dict(r) for r in order_item_rows],
        "payments": [dict(r) for r in payment_rows],
        "reservations": [dict(r) for r in reservation_rows],
        "promotion_redemptions": [dict(r) for r in redemption_rows],
        "idempotency_keys": idempotency_keys,
        "outbox_jobs": [dict(r) for r in outbox_rows],
        "inventory_movements": [dict(r) for r in movement_rows],
        "refunds": [dict(r) for r in refund_rows],
        "substitutions": [dict(r) for r in substitution_rows],
        "delivery_attempts": [dict(r) for r in delivery_attempt_rows],
        "audit_logs": parsed_audits,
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

        if action == "inspect_inventory_valuation":
            rows = await conn.fetch(
                """
                SELECT ii.product_id,
                       p.sku,
                       p.name,
                       p.pricing_unit,
                       p.unit_price_incl_vat,
                       p.deposit_amount_eur,
                       tc.rate AS vat_rate,
                       ii.on_hand_qty,
                       ii.reserved_qty,
                       COALESCE(mv.delta_sum, 0) AS movement_delta_sum
                FROM inventory_items ii
                JOIN products p ON p.id = ii.product_id
                JOIN tax_categories tc ON tc.id = p.tax_category_id
                LEFT JOIN (
                    SELECT product_id, SUM(delta_qty) AS delta_sum
                    FROM inventory_movements
                    GROUP BY product_id
                ) mv ON mv.product_id = ii.product_id
                ORDER BY p.sku ASC
                """
            )
            items_out: list[dict[str, Any]] = []
            total_retail_eur = Decimal("0.00")
            total_deposit_eur = Decimal("0.00")
            total_reserved_retail_eur = Decimal("0.00")
            for row in rows:
                on_hand = Decimal(row["on_hand_qty"])
                reserved = Decimal(row["reserved_qty"])
                unit_price = Decimal(row["unit_price_incl_vat"])
                deposit_unit = Decimal(row["deposit_amount_eur"])
                retail_val = (on_hand * unit_price).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                deposit_val = (on_hand * deposit_unit).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                reserved_val = (reserved * unit_price).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                total_retail_eur += retail_val
                total_deposit_eur += deposit_val
                total_reserved_retail_eur += reserved_val
                items_out.append(
                    {
                        "product_id": row["product_id"],
                        "sku": row["sku"],
                        "name": row["name"],
                        "pricing_unit": row["pricing_unit"],
                        "unit_price_incl_vat": unit_price,
                        "deposit_amount_eur": deposit_unit,
                        "vat_rate": Decimal(row["vat_rate"]),
                        "on_hand_qty": on_hand,
                        "reserved_qty": reserved,
                        "available_qty": max(Decimal("0.000"), on_hand - reserved),
                        "movement_delta_sum": Decimal(row["movement_delta_sum"]),
                        "retail_value_incl_vat_eur": retail_val,
                        "deposit_liability_eur": deposit_val,
                        "gross_value_incl_drs_eur": (retail_val + deposit_val).quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        ),
                    }
                )
            return {
                "items": items_out,
                "total_retail_value_incl_vat_eur": total_retail_eur.quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                ),
                "total_deposit_liability_eur": total_deposit_eur.quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                ),
                "total_gross_value_incl_drs_eur": (
                    total_retail_eur + total_deposit_eur
                ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
                "total_reserved_retail_value_eur": total_reserved_retail_eur.quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                ),
            }

        if action == "age_pending_refunds":
            order_id = UUID(str(payload["order_id"]))
            seconds_ago = int(payload.get("seconds_ago", 180))
            updated = await conn.fetch(
                """
                UPDATE refunds
                SET created_at = NOW() - make_interval(secs => $2),
                    lease_expires_at = CASE
                        WHEN locked_by IS NOT NULL AND locked_by LIKE 'quarantine:%'
                        THEN lease_expires_at
                        ELSE NULL
                    END
                WHERE order_id = $1::uuid AND status = 'PENDING'
                RETURNING id, status, locked_by
                """,
                order_id,
                seconds_ago,
            )
            return {
                "updated_count": len(updated),
                "refunds": [dict(r) for r in updated],
            }

        if action == "enqueue_recover_stale_payments":
            job_id = uuid4()
            dedupe_key = str(payload["dedupe_key"])
            now = datetime.now(UTC)
            await conn.execute(
                """
                INSERT INTO outbox_jobs
                    (id, job_type, dedupe_key, payload, status, attempts,
                     max_attempts, next_retry_at, created_at)
                VALUES
                    ($1::uuid, 'RECOVER_STALE_PAYMENTS', $2, $3::jsonb, 'PENDING', 0, 5, $4, $4)
                ON CONFLICT (dedupe_key) DO NOTHING
                """,
                job_id,
                dedupe_key,
                json.dumps({"scheduled_at": now.isoformat()}),
                now,
            )
            return {"enqueued": True, "dedupe_key": dedupe_key, "job_id": job_id}

        if action == "enqueue_reconcile_stripe":
            job_id = uuid4()
            dedupe_key = str(payload["dedupe_key"])
            job_payload = {
                "event": "RECONCILE_STRIPE",
                "period_start": str(payload["period_start"]),
                "period_end": str(payload["period_end"]),
                "rerun": bool(payload.get("rerun", False)),
            }
            now = datetime.now(UTC)
            await conn.execute(
                """
                INSERT INTO outbox_jobs
                    (id, job_type, dedupe_key, payload, status, attempts,
                     max_attempts, next_retry_at, created_at)
                VALUES
                    ($1::uuid, 'RECONCILE_STRIPE', $2, $3::jsonb, 'PENDING', 0, 5, $4, $4)
                ON CONFLICT (dedupe_key) DO NOTHING
                """,
                job_id,
                dedupe_key,
                json.dumps(job_payload),
                now,
            )
            return {"enqueued": True, "dedupe_key": dedupe_key, "job_id": job_id}

        if action == "inspect_reconciliation_runs":
            run_rows = await conn.fetch(
                """
                SELECT id, period_start, period_end, stripe_net_eur, ledger_net_eur,
                       discrepancy_count, discrepancies_json, summary_json,
                       status, error_message, started_at, completed_at
                FROM reconciliation_runs
                ORDER BY created_at DESC
                LIMIT 20
                """
            )
            runs_out: list[dict[str, Any]] = []
            for row in run_rows:
                item = dict(row)
                if isinstance(item.get("discrepancies_json"), str):
                    item["discrepancies_json"] = json.loads(item["discrepancies_json"])
                if isinstance(item.get("summary_json"), str):
                    item["summary_json"] = json.loads(item["summary_json"])
                runs_out.append(item)

            alert_jobs = await conn.fetch(
                """
                SELECT id, job_type, dedupe_key, status, payload->>'event' AS event,
                       payload->>'to_email' AS to_email,
                       payload->>'run_id' AS run_id
                FROM outbox_jobs
                WHERE payload->>'event' = 'RECONCILIATION_MISMATCH_ALERT'
                ORDER BY created_at DESC
                """
            )
            mismatch_audits = await conn.fetch(
                """
                SELECT id, action, entity_id, after_state, created_at
                FROM audit_logs
                WHERE action IN (
                    'STRIPE_RECONCILIATION_MISMATCH',
                    'RECONCILE_SAFE_PENDING_REFUND_FINALIZED'
                )
                ORDER BY created_at DESC
                """
            )
            parsed_mismatch_audits = []
            for row in mismatch_audits:
                a_item = dict(row)
                if isinstance(a_item.get("after_state"), str):
                    a_item["after_state"] = json.loads(a_item["after_state"])
                parsed_mismatch_audits.append(a_item)

            return {
                "runs": runs_out,
                "alert_jobs": [dict(r) for r in alert_jobs],
                "audit_logs": parsed_mismatch_audits,
            }

        if action == "expire_order_reservations":
            order_id = UUID(str(payload["order_id"]))
            seconds_ago = int(payload.get("seconds_ago", 300))
            updated = await conn.fetch(
                """
                UPDATE stock_reservations
                SET expires_at = NOW() - make_interval(secs => $2)
                WHERE order_id = $1::uuid AND status = 'ACTIVE'
                RETURNING id, status, expires_at
                """,
                order_id,
                seconds_ago,
            )
            return {
                "updated_count": len(updated),
                "reservation_ids": [r["id"] for r in updated],
            }

        if action == "block_open_slots":
            slot_type = str(payload["slot_type"])
            updated = await conn.fetch(
                """
                UPDATE fulfilment_slots
                SET is_blocked = TRUE
                WHERE slot_type = $1 AND is_blocked = FALSE
                RETURNING id
                """,
                slot_type,
            )
            return {
                "blocked_slot_ids": [r["id"] for r in updated],
            }

        if action == "restore_unblocked_slots":
            slot_ids = [UUID(str(sid)) for sid in payload.get("slot_ids", [])]
            if not slot_ids:
                return {"restored_count": 0}
            updated = await conn.fetch(
                """
                UPDATE fulfilment_slots
                SET is_blocked = FALSE
                WHERE id = ANY($1::uuid[])
                RETURNING id
                """,
                slot_ids,
            )
            return {"restored_count": len(updated)}

        if action == "set_user_active_state":
            row = await conn.fetchrow(
                """
                UPDATE users
                SET is_active = $2
                WHERE lower(email) = lower($1)
                RETURNING id, email, is_active
                """,
                str(payload["email"]),
                bool(payload["is_active"]),
            )
            if row is None:
                raise ValueError(f"Unknown user email: {payload['email']}")
            return dict(row)

        if action == "expire_slot_cutoff":
            slot_id = UUID(str(payload["slot_id"]))
            seconds_ago = int(payload.get("seconds_ago", 300))
            prev = await conn.fetchrow(
                "SELECT id, cutoff_at FROM fulfilment_slots WHERE id = $1::uuid",
                slot_id,
            )
            if prev is None:
                raise ValueError(f"Unknown slot_id: {payload['slot_id']}")
            updated = await conn.fetchrow(
                """
                UPDATE fulfilment_slots
                SET cutoff_at = NOW() - make_interval(secs => $2)
                WHERE id = $1::uuid
                RETURNING id, cutoff_at
                """,
                slot_id,
                seconds_ago,
            )
            return {
                "slot_id": prev["id"],
                "previous_cutoff_at": prev["cutoff_at"],
                "new_cutoff_at": updated["cutoff_at"] if updated else None,
            }

        if action == "restore_slot_cutoff":
            slot_id = UUID(str(payload["slot_id"]))
            previous_cutoff = datetime.fromisoformat(str(payload["cutoff_at"]))
            updated = await conn.fetchrow(
                """
                UPDATE fulfilment_slots
                SET cutoff_at = $2
                WHERE id = $1::uuid
                RETURNING id, cutoff_at
                """,
                slot_id,
                previous_cutoff,
            )
            if updated is None:
                raise ValueError(f"Unknown slot_id: {payload['slot_id']}")
            return {"slot_id": updated["id"], "cutoff_at": updated["cutoff_at"]}

        if action == "inspect_returns_refunds":
            order_id = UUID(str(payload["order_id"]))
            refund_request_rows = await conn.fetch(
                """
                SELECT id, request_number, order_id, status, requested_amount,
                       approved_amount, requires_return, refund_id
                FROM refund_requests
                WHERE order_id = $1::uuid
                ORDER BY created_at ASC, id ASC
                """,
                order_id,
            )
            return_request_rows = await conn.fetch(
                """
                SELECT id, return_number, order_id, refund_request_id, status,
                       return_method, received_at, inspected_at
                FROM return_requests
                WHERE order_id = $1::uuid
                ORDER BY created_at ASC, id ASC
                """,
                order_id,
            )
            return_ids = [r["id"] for r in return_request_rows]
            return_item_rows = (
                await conn.fetch(
                    """
                    SELECT id, return_id, order_item_id, product_id,
                           requested_qty, received_qty, restockable_qty,
                           damaged_qty, disposed_qty, inspection_note
                    FROM return_items
                    WHERE return_id = ANY($1::uuid[])
                    ORDER BY id ASC
                    """,
                    return_ids,
                )
                if return_ids
                else []
            )
            movement_rows = (
                await conn.fetch(
                    """
                    SELECT id, product_id, delta_qty, reason, reference_id
                    FROM inventory_movements
                    WHERE reference_id = ANY($1::uuid[])
                    ORDER BY created_at ASC, id ASC
                    """,
                    return_ids,
                )
                if return_ids
                else []
            )
            return {
                "refund_requests": [dict(r) for r in refund_request_rows],
                "return_requests": [dict(r) for r in return_request_rows],
                "return_items": [dict(r) for r in return_item_rows],
                "return_inventory_movements": [dict(r) for r in movement_rows],
            }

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
