import { execFileSync } from "node:child_process";
import path from "node:path";
import { resolveBackendPython, resolveDatabaseUrl } from "./env";

export interface DbOrderRow {
  id: string;
  order_number: string;
  slot_id: string;
  promotion_id: string | null;
  fulfilment_type: "DELIVERY" | "COLLECTION";
  status: string;
  total_amount: string;
}

export interface DbPaymentRow {
  id: string;
  order_id: string;
  stripe_payment_intent_id: string;
  status: string;
  amount_authorized: string;
  amount_captured: string;
  amount_refunded: string;
}

export interface DbReservationRow {
  id: string;
  order_id: string;
  product_id: string;
  sku: string;
  qty: string;
  status: "ACTIVE" | "COMMITTED" | "RELEASED" | "EXPIRED";
  expires_at: string;
}

export interface DbCustomerSnapshot {
  found: boolean;
  user_id?: string;
  customer_id?: string;
  cart_item_count: number;
  cart_promo_code: string | null;
  orders: DbOrderRow[];
  payments: DbPaymentRow[];
  reservations: DbReservationRow[];
  promotion_redemptions: Array<{
    id: string;
    promotion_id: string;
    order_id: string;
    discount_applied_eur: string;
  }>;
  idempotency_keys: Array<{
    key: string;
    status: "IN_PROGRESS" | "COMPLETED";
    response_status: number | null;
    order_id_in_body: string | null;
  }>;
  outbox_jobs: Array<{
    id: string;
    job_type: string;
    dedupe_key: string | null;
    status: string;
    event: string | null;
    order_id_in_payload: string | null;
  }>;
  inventory_movements: Array<{
    id: string;
    product_id: string;
    delta_qty: string;
    reason: string;
    reference_id: string | null;
  }>;
  refunds: Array<{
    id: string;
    order_id: string;
    stripe_refund_id: string | null;
    amount: string;
    reason: string;
    status: string;
  }>;
  substitutions: Array<{
    id: string;
    order_id: string;
    order_item_id: string;
    original_product_id: string;
    substitute_product_id: string;
    substitute_name_snapshot: string;
    refund_delta_eur: string;
  }>;
  delivery_attempts: Array<{
    id: string;
    order_id: string;
    attempt_number: number;
    driver_name: string;
    outcome: string;
    failure_reason: string | null;
  }>;
}

export function onlyItem<T>(items: T[], label = "item"): T {
  if (items.length !== 1) {
    throw new Error(`Expected exactly 1 ${label}, got ${items.length}.`);
  }
  return items[0] as T;
}

export interface DbInventorySnapshot {
  product_id: string;
  sku: string;
  on_hand_qty: string;
  reserved_qty: string;
}

export interface DbSlotSnapshot {
  id: string;
  slot_type: "DELIVERY" | "COLLECTION";
  max_orders: number;
  reserved_count: number;
  is_blocked: boolean;
}

function runDbHelper<T>(action: string, payload: Record<string, unknown>): T {
  const scriptPath = path.resolve(__dirname, "../scripts/db_helper.py");
  const stdout = execFileSync(
    resolveBackendPython(),
    [scriptPath, action, JSON.stringify(payload)],
    {
      encoding: "utf-8",
      env: {
        ...process.env,
        E2E_DATABASE_URL: resolveDatabaseUrl(),
      },
    },
  );
  return JSON.parse(stdout.trim()) as T;
}

export function inspectCustomerDbState(email: string): DbCustomerSnapshot {
  return runDbHelper<DbCustomerSnapshot>("inspect_customer", { email });
}

export function inspectInventoryDbState(sku: string): DbInventorySnapshot {
  return runDbHelper<DbInventorySnapshot>("inspect_inventory", { sku });
}

export function setInventoryDbState(
  sku: string,
  onHandQty: string,
  reservedQty: string,
): DbInventorySnapshot {
  return runDbHelper<DbInventorySnapshot>("set_inventory", {
    sku,
    on_hand_qty: onHandQty,
    reserved_qty: reservedQty,
  });
}

export function inspectSlotDbState(slotId: string): DbSlotSnapshot {
  return runDbHelper<DbSlotSnapshot>("inspect_slot", { slot_id: slotId });
}

export function setSlotReservedCountDbState(slotId: string, reservedCount: number): DbSlotSnapshot {
  return runDbHelper<DbSlotSnapshot>("set_slot_reserved_count", {
    slot_id: slotId,
    reserved_count: reservedCount,
  });
}

export function inspectPromoDbState(code: string): {
  id: string;
  code: string;
  current_uses: number;
  max_total_uses: number | null;
} {
  return runDbHelper("inspect_promo", { code });
}
