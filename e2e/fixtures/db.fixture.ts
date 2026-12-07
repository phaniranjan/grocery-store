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
  subtotal_incl_vat: string;
  discount_amount: string;
  delivery_fee_incl_vat: string;
  delivery_fee_vat: string;
  deposit_total: string;
  vat_total: string;
  total_amount: string;
}

export interface DbOrderItemRow {
  id: string;
  order_id: string;
  product_id: string;
  sku_snapshot: string;
  pricing_unit: "UNIT" | "KG";
  ordered_qty: string;
  picked_qty: string | null;
  unit_price_incl_vat: string;
  discount_allocated: string;
  vat_rate: string;
  vat_amount: string;
  deposit_amount: string;
  line_total: string;
  pick_status: string;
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
  order_items: DbOrderItemRow[];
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
    locked_by: string | null;
    lease_expires_at: string | null;
    initiated_by_user_id: string | null;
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
  audit_logs: Array<{
    id: string;
    action: string;
    entity_type: string;
    entity_id: string | null;
    after_state: Record<string, unknown> | null;
    created_at: string;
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

export interface DbInventoryValuationItem {
  product_id: string;
  sku: string;
  name: string;
  pricing_unit: "UNIT" | "KG";
  unit_price_incl_vat: string;
  deposit_amount_eur: string;
  vat_rate: string;
  on_hand_qty: string;
  reserved_qty: string;
  available_qty: string;
  movement_delta_sum: string;
  retail_value_incl_vat_eur: string;
  deposit_liability_eur: string;
  gross_value_incl_drs_eur: string;
}

export interface DbInventoryValuationSnapshot {
  items: DbInventoryValuationItem[];
  total_retail_value_incl_vat_eur: string;
  total_deposit_liability_eur: string;
  total_gross_value_incl_drs_eur: string;
  total_reserved_retail_value_eur: string;
}

export interface DbReconciliationRunRow {
  id: string;
  period_start: string;
  period_end: string;
  stripe_net_eur: string;
  ledger_net_eur: string;
  discrepancy_count: number;
  discrepancies_json: Array<Record<string, unknown>>;
  summary_json: Record<string, unknown>;
  status: string;
  error_message: string | null;
  started_at: string;
  completed_at: string | null;
}

export interface DbReconciliationSnapshot {
  runs: DbReconciliationRunRow[];
  alert_jobs: Array<{
    id: string;
    job_type: string;
    dedupe_key: string | null;
    status: string;
    event: string | null;
    to_email: string | null;
    run_id: string | null;
  }>;
  audit_logs: Array<{
    id: string;
    action: string;
    entity_id: string | null;
    after_state: Record<string, unknown> | null;
    created_at: string;
  }>;
}

export function inspectPromoDbState(code: string): {
  id: string;
  code: string;
  current_uses: number;
  max_total_uses: number | null;
} {
  return runDbHelper("inspect_promo", { code });
}

export function inspectInventoryValuationDbState(): DbInventoryValuationSnapshot {
  return runDbHelper<DbInventoryValuationSnapshot>("inspect_inventory_valuation", {});
}

export function agePendingRefundsDbState(
  orderId: string,
  secondsAgo = 180,
): { updated_count: number } {
  return runDbHelper<{ updated_count: number }>("age_pending_refunds", {
    order_id: orderId,
    seconds_ago: secondsAgo,
  });
}

export function enqueueRecoverStalePaymentsJob(
  dedupeKey: string,
): { enqueued: boolean; dedupe_key: string; job_id: string } {
  return runDbHelper("enqueue_recover_stale_payments", {
    dedupe_key: dedupeKey,
  });
}

export function enqueueReconcileStripeJob(params: {
  dedupeKey: string;
  periodStart: string;
  periodEnd: string;
  rerun?: boolean;
}): { enqueued: boolean; dedupe_key: string; job_id: string } {
  return runDbHelper("enqueue_reconcile_stripe", {
    dedupe_key: params.dedupeKey,
    period_start: params.periodStart,
    period_end: params.periodEnd,
    rerun: params.rerun ?? false,
  });
}

export function inspectReconciliationDbState(): DbReconciliationSnapshot {
  return runDbHelper<DbReconciliationSnapshot>("inspect_reconciliation_runs", {});
}

export function expireOrderReservationsDbState(
  orderId: string,
  secondsAgo = 300,
): { updated_count: number; reservation_ids: string[] } {
  return runDbHelper("expire_order_reservations", {
    order_id: orderId,
    seconds_ago: secondsAgo,
  });
}

export function blockOpenSlotsDbState(
  slotType: "DELIVERY" | "COLLECTION",
): { blocked_slot_ids: string[] } {
  return runDbHelper("block_open_slots", { slot_type: slotType });
}

export function restoreUnblockedSlotsDbState(
  slotIds: string[],
): { restored_count: number } {
  return runDbHelper("restore_unblocked_slots", { slot_ids: slotIds });
}

export function setCustomerActiveDbState(
  email: string,
  isActive: boolean,
): { id: string; email: string; is_active: boolean } {
  return runDbHelper("set_user_active_state", { email, is_active: isActive });
}

export function expireSlotCutoffDbState(
  slotId: string,
  secondsAgo = 300,
): { slot_id: string; previous_cutoff_at: string; new_cutoff_at: string } {
  return runDbHelper("expire_slot_cutoff", {
    slot_id: slotId,
    seconds_ago: secondsAgo,
  });
}

export function restoreSlotCutoffDbState(
  slotId: string,
  cutoffAt: string,
): { slot_id: string; cutoff_at: string } {
  return runDbHelper("restore_slot_cutoff", {
    slot_id: slotId,
    cutoff_at: cutoffAt,
  });
}

export interface DbReturnsRefundsSnapshot {
  refund_requests: Array<{
    id: string;
    request_number: string;
    order_id: string;
    status: string;
    requested_amount: string;
    approved_amount: string | null;
    requires_return: boolean;
    refund_id: string | null;
  }>;
  return_requests: Array<{
    id: string;
    return_number: string;
    order_id: string;
    refund_request_id: string | null;
    status: string;
    return_method: string;
    received_at: string | null;
    inspected_at: string | null;
  }>;
  return_items: Array<{
    id: string;
    return_id: string;
    order_item_id: string;
    product_id: string;
    requested_qty: string;
    received_qty: string;
    restockable_qty: string;
    damaged_qty: string;
    disposed_qty: string;
    inspection_note: string | null;
  }>;
  return_inventory_movements: Array<{
    id: string;
    product_id: string;
    delta_qty: string;
    reason: string;
    reference_id: string | null;
  }>;
}

export function inspectReturnsRefundsDbState(orderId: string): DbReturnsRefundsSnapshot {
  return runDbHelper<DbReturnsRefundsSnapshot>("inspect_returns_refunds", {
    order_id: orderId,
  });
}
