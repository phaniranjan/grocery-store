"use client";

import Link from "next/link";
import { useState, type FormEvent } from "react";
import {
  collectionStatusBadgeTone,
  deliveryStatusBadgeTone,
  formatCollectionStatusLabel,
  formatDateTimeDublin,
  formatDeliveryStatusLabel,
  formatEur,
  formatFulfilmentTypeLabel,
  formatOrderStatusLabel,
  formatPaymentStatusLabel,
  formatPickStatusLabel,
  formatSlotWindow,
  orderStatusBadgeTone,
  parseOpsBffError,
  paymentStatusBadgeTone,
  pickStatusBadgeTone,
} from "@/components/admin/ops/ops-helpers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { isManagerRole, type UserRole } from "@/lib/auth/roles";
import type { OrderDetailResponse, OrderItemResponse, OrderStatus } from "@/lib/ops/types";

interface CatalogueSearchProduct {
  id: string;
  sku: string;
  name: string;
  price_incl_vat: string;
  pricing_unit: "UNIT" | "KG";
  unit_display_label: string;
  is_in_stock: boolean;
}

export interface OrderDetailPanelProps {
  order: OrderDetailResponse;
  userRole: UserRole;
  onOrderUpdated: (updated: OrderDetailResponse, statusMessage: string) => void;
  onSessionExpired: () => void;
}

export function OrderDetailPanel({
  order,
  userRole,
  onOrderUpdated,
  onSessionExpired,
}: OrderDetailPanelProps) {
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  // Cancel confirmation (MANAGER_ROLES only)
  const [showCancelForm, setShowCancelForm] = useState(false);
  const [cancelReason, setCancelReason] = useState("Store requested cancellation");

  // Partial pick inline editor per item
  const [partialPickItemId, setPartialPickItemId] = useState<string | null>(null);
  const [pickedQtyInput, setPickedQtyInput] = useState("");
  const [actualWeightInput, setActualWeightInput] = useState("");

  // Substitution inline editor per item
  const [subItemId, setSubItemId] = useState<string | null>(null);
  const [subQuery, setSubQuery] = useState("");
  const [subCandidates, setSubCandidates] = useState<CatalogueSearchProduct[]>([]);
  const [subSearching, setSubSearching] = useState(false);
  const [selectedSubProductId, setSelectedSubProductId] = useState("");
  const [subQtyInput, setSubQtyInput] = useState("");
  const [subReasonInput, setSubReasonInput] = useState("Original product unavailable");

  const canManageOrderCancellation = isManagerRole(userRole);
  const canTransitionToPicking = order.status === "CONFIRMED";
  const canTransitionToPacked = order.status === "PICKING";
  const canCancelOrder =
    canManageOrderCancellation &&
    (order.status === "CONFIRMED" || order.status === "PICKING");

  const unresolvedCount = order.items.filter((item) => item.pick_status === "PENDING").length;

  async function handleStatusTransition(toStatus: OrderStatus, reason?: string) {
    setBusyKey(`status-${toStatus}`);
    setErrorMessage(null);
    try {
      const response = await fetch(`/api/admin/orders/${order.id}/status`, {
        method: "PATCH",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          to_status: toStatus,
          ...(reason?.trim() ? { reason: reason.trim() } : {}),
        }),
      });
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        setErrorMessage(
          await parseOpsBffError(response, "Unable to update order status."),
        );
        return;
      }
      const updated = (await response.json()) as OrderDetailResponse;
      setShowCancelForm(false);
      onOrderUpdated(
        updated,
        `Order ${updated.order_number} moved to ${formatOrderStatusLabel(updated.status)}.`,
      );
    } catch {
      setErrorMessage("Network error while updating order status.");
    } finally {
      setBusyKey(null);
    }
  }

  async function handlePickItem(
    item: OrderItemResponse,
    action: "PICKED" | "OUT_OF_STOCK",
    options: { pickedQty?: string; actualWeightGrams?: string } = {},
  ) {
    setBusyKey(`pick-${item.id}-${action}`);
    setErrorMessage(null);
    try {
      const payload: Record<string, unknown> = { action };
      if (action === "PICKED") {
        if (options.pickedQty?.trim()) {
          payload.picked_qty = options.pickedQty.trim();
        }
        if (options.actualWeightGrams?.trim()) {
          const parsedWeight = Number.parseInt(options.actualWeightGrams.trim(), 10);
          if (!Number.isFinite(parsedWeight) || parsedWeight <= 0) {
            setErrorMessage("Actual weight must be a positive whole number of grams.");
            setBusyKey(null);
            return;
          }
          payload.actual_weight_grams = parsedWeight;
        }
      }

      const response = await fetch(`/api/admin/orders/${order.id}/items/${item.id}/pick`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        setErrorMessage(
          await parseOpsBffError(response, "Unable to record pick status for item."),
        );
        return;
      }
      const updated = (await response.json()) as OrderDetailResponse;
      setPartialPickItemId(null);
      setPickedQtyInput("");
      setActualWeightInput("");
      onOrderUpdated(
        updated,
        action === "PICKED"
          ? `Recorded picked quantity for ${item.product_name_snapshot}.`
          : `Marked ${item.product_name_snapshot} as Out of Stock.`,
      );
    } catch {
      setErrorMessage("Network error while updating picked item.");
    } finally {
      setBusyKey(null);
    }
  }

  async function loadSubstituteCandidates(originalProductId: string, query: string) {
    setSubSearching(true);
    setErrorMessage(null);
    try {
      const params = new URLSearchParams({
        in_stock_only: "true",
        limit: "20",
        offset: "0",
      });
      if (query.trim()) {
        params.set("q", query.trim());
      }
      const response = await fetch(`/api/catalogue/products?${params.toString()}`, {
        method: "GET",
        credentials: "same-origin",
      });
      if (!response.ok) {
        setErrorMessage("Unable to search in-stock substitute products.");
        return;
      }
      const data = (await response.json()) as { items?: CatalogueSearchProduct[] };
      const candidates = (data.items ?? []).filter(
        (prod) => prod.id !== originalProductId && prod.is_in_stock,
      );
      setSubCandidates(candidates);
      if (candidates.length > 0) {
        const firstId = candidates[0]?.id ?? "";
        setSelectedSubProductId((current) =>
          candidates.some((cand) => cand.id === current) ? current : firstId,
        );
      } else {
        setSelectedSubProductId("");
      }
    } catch {
      setErrorMessage("Network error while searching substitute products.");
    } finally {
      setSubSearching(false);
    }
  }

  function openSubstituteEditor(item: OrderItemResponse) {
    setPartialPickItemId(null);
    setSubItemId(item.id);
    setSubQuery("");
    setSubQtyInput(item.ordered_qty);
    setSubReasonInput("Shelf stock unavailable");
    setSelectedSubProductId("");
    void loadSubstituteCandidates(item.product_id, "");
  }

  async function handleSubmitSubstitution(e: FormEvent, item: OrderItemResponse) {
    e.preventDefault();
    if (!selectedSubProductId) {
      setErrorMessage("Please select an in-stock substitute product.");
      return;
    }
    setBusyKey(`sub-${item.id}`);
    setErrorMessage(null);
    try {
      const payload: Record<string, unknown> = {
        substitute_product_id: selectedSubProductId,
      };
      if (subQtyInput.trim()) {
        payload.substitute_qty = subQtyInput.trim();
      }
      if (subReasonInput.trim()) {
        payload.reason = subReasonInput.trim();
      }

      const response = await fetch(
        `/api/admin/orders/${order.id}/items/${item.id}/substitute`,
        {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        },
      );
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        setErrorMessage(
          await parseOpsBffError(response, "Unable to substitute order item."),
        );
        return;
      }
      const updated = (await response.json()) as OrderDetailResponse;
      setSubItemId(null);
      setSubCandidates([]);
      onOrderUpdated(
        updated,
        `Applied substitute for ${item.product_name_snapshot}.`,
      );
    } catch {
      setErrorMessage("Network error while recording substitution.");
    } finally {
      setBusyKey(null);
    }
  }

  return (
    <div className="space-y-4">
      <Card className="p-5">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-lg font-bold text-stone-900">
                Order {order.order_number}
              </h2>
              <Badge tone={orderStatusBadgeTone(order.status)}>
                {formatOrderStatusLabel(order.status)}
              </Badge>
              <Badge tone="neutral">{formatFulfilmentTypeLabel(order.fulfilment_type)}</Badge>
              {order.payment ? (
                <Badge tone={paymentStatusBadgeTone(order.payment.status)}>
                  Payment: {formatPaymentStatusLabel(order.payment.status)}
                </Badge>
              ) : null}
            </div>
            <p className="mt-1 text-xs text-stone-600">
              Slot: {formatSlotWindow(order.slot)} • Placed {formatDateTimeDublin(order.created_at)}
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {canTransitionToPicking ? (
              <Button
                type="button"
                className="min-h-9 px-3 py-1.5 text-xs"
                disabled={busyKey !== null}
                onClick={() => void handleStatusTransition("PICKING", "Picking started")}
              >
                {busyKey === "status-PICKING" ? "Starting..." : "Start Picking"}
              </Button>
            ) : null}

            {canTransitionToPacked ? (
              <Button
                type="button"
                className="min-h-9 px-3 py-1.5 text-xs"
                disabled={busyKey !== null || unresolvedCount > 0}
                onClick={() => void handleStatusTransition("PACKED", "All items picked and packed")}
              >
                {busyKey === "status-PACKED" ? "Packing..." : "Mark Packed"}
              </Button>
            ) : null}

            {order.status === "PACKED" ||
            order.status === "OUT_FOR_DELIVERY" ||
            order.status === "READY_FOR_COLLECTION" ? (
              <Link
                href={`/admin/fulfilment?tab=${order.fulfilment_type === "DELIVERY" ? "deliveries" : "collections"}`}
                className="inline-flex min-h-9 items-center justify-center rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-xs font-semibold text-stone-800 hover:bg-stone-50"
              >
                Open Fulfilment Desk
              </Link>
            ) : null}

            {canCancelOrder ? (
              <Button
                type="button"
                variant="secondary"
                className="min-h-9 px-3 py-1.5 text-xs"
                disabled={busyKey !== null}
                onClick={() => setShowCancelForm((prev) => !prev)}
              >
                Cancel Order
              </Button>
            ) : null}
          </div>
        </div>

        {canTransitionToPacked && unresolvedCount > 0 ? (
          <p className="mt-3 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900">
            Resolve all {unresolvedCount} remaining pending item{unresolvedCount === 1 ? "" : "s"} before marking this order as Packed.
          </p>
        ) : null}

        {showCancelForm && canCancelOrder ? (
          <div className="mt-4 rounded-xl border border-red-200 bg-red-50 p-4">
            <h3 className="text-sm font-semibold text-red-900">
              Confirm Store Cancellation
            </h3>
            <p className="mt-1 text-xs text-red-800">
              Cancelling releases active stock reservations, restores slot capacity, and voids/refunds payment.
            </p>
            <div className="mt-3 flex flex-col gap-2 sm:flex-row sm:items-end">
              <div className="flex-1">
                <label
                  htmlFor={`cancel-reason-${order.id}`}
                  className="block text-xs font-medium text-red-900"
                >
                  Cancellation reason
                </label>
                <input
                  id={`cancel-reason-${order.id}`}
                  type="text"
                  value={cancelReason}
                  onChange={(e) => setCancelReason(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-red-300 bg-white px-3 py-1.5 text-sm text-stone-900"
                />
              </div>
              <div className="flex gap-2">
                <Button
                  type="button"
                  className="min-h-9 px-3 py-1.5 text-xs"
                  disabled={busyKey !== null}
                  onClick={() => void handleStatusTransition("CANCELLED", cancelReason)}
                >
                  {busyKey === "status-CANCELLED" ? "Cancelling..." : "Confirm Cancel"}
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  className="min-h-9 px-3 py-1.5 text-xs"
                  onClick={() => setShowCancelForm(false)}
                >
                  Keep Order
                </Button>
              </div>
            </div>
          </div>
        ) : null}

        {errorMessage ? (
          <div
            role="alert"
            className="mt-3 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-800"
          >
            {errorMessage}
          </div>
        ) : null}

        <div className="mt-4 grid gap-4 md:grid-cols-3">
          <div className="rounded-xl border border-stone-200 bg-stone-50 p-3.5 text-xs">
            <p className="font-semibold uppercase tracking-wide text-stone-500">
              {order.fulfilment_type === "DELIVERY" ? "Delivery Details" : "Click & Collect"}
            </p>
            {order.fulfilment_type === "DELIVERY" && order.delivery_fulfilment ? (
              <div className="mt-2 space-y-1 text-stone-700">
                <p className="font-semibold text-stone-900">
                  {order.delivery_fulfilment.recipient_name}
                </p>
                <p>
                  {order.delivery_fulfilment.line_1}
                  {order.delivery_fulfilment.line_2 ? `, ${order.delivery_fulfilment.line_2}` : ""}
                </p>
                <p>
                  {order.delivery_fulfilment.city}, {order.delivery_fulfilment.county} •{" "}
                  {order.delivery_fulfilment.eircode}
                </p>
                <p>Phone: {order.delivery_fulfilment.phone}</p>
                <div className="pt-1">
                  <Badge tone={deliveryStatusBadgeTone(order.delivery_fulfilment.status)}>
                    {formatDeliveryStatusLabel(order.delivery_fulfilment.status)}
                  </Badge>
                </div>
                {order.delivery_fulfilment.driver_name ? (
                  <p>Driver: {order.delivery_fulfilment.driver_name}</p>
                ) : null}
              </div>
            ) : order.fulfilment_type === "COLLECTION" && order.collection_fulfilment ? (
              <div className="mt-2 space-y-1 text-stone-700">
                <p>
                  Pickup Code:{" "}
                  <span className="font-mono text-sm font-bold text-stone-900">
                    {order.collection_fulfilment.pickup_code}
                  </span>
                </p>
                <p>
                  Staging Zone:{" "}
                  <span className="font-medium text-stone-900">
                    {order.collection_fulfilment.staging_zone || "Not staged yet"}
                  </span>
                </p>
                <div className="pt-1">
                  <Badge tone={collectionStatusBadgeTone(order.collection_fulfilment.status)}>
                    {formatCollectionStatusLabel(order.collection_fulfilment.status)}
                  </Badge>
                </div>
              </div>
            ) : (
              <p className="mt-2 text-stone-500">No fulfilment snapshot available.</p>
            )}
            {order.customer_notes ? (
              <p className="mt-2 border-t border-stone-200 pt-2 text-stone-600">
                Customer note: {order.customer_notes}
              </p>
            ) : null}
          </div>

          <div className="rounded-xl border border-stone-200 bg-stone-50 p-3.5 text-xs">
            <p className="font-semibold uppercase tracking-wide text-stone-500">
              Totals &amp; Irish VAT / DRS
            </p>
            <dl className="mt-2 space-y-1 text-stone-700">
              <div className="flex justify-between">
                <dt>Subtotal (incl. VAT)</dt>
                <dd className="font-medium text-stone-900">{formatEur(order.subtotal_incl_vat)}</dd>
              </div>
              <div className="flex justify-between">
                <dt>Delivery Fee (incl. VAT)</dt>
                <dd className="font-medium text-stone-900">{formatEur(order.delivery_fee_incl_vat)}</dd>
              </div>
              <div className="flex justify-between">
                <dt>DRS Deposits</dt>
                <dd className="font-medium text-stone-900">{formatEur(order.deposit_total)}</dd>
              </div>
              <div className="flex justify-between">
                <dt>Discounts</dt>
                <dd className="font-medium text-stone-900">-{formatEur(order.discount_amount)}</dd>
              </div>
              <div className="flex justify-between">
                <dt>VAT Total</dt>
                <dd className="font-medium text-stone-900">{formatEur(order.vat_total)}</dd>
              </div>
              <div className="flex justify-between border-t border-stone-200 pt-1 text-sm font-bold text-stone-900">
                <dt>Order Total</dt>
                <dd>{formatEur(order.total_amount)}</dd>
              </div>
            </dl>
          </div>

          <div className="rounded-xl border border-stone-200 bg-stone-50 p-3.5 text-xs">
            <p className="font-semibold uppercase tracking-wide text-stone-500">
              Payment &amp; Refunds
            </p>
            {order.payment ? (
              <dl className="mt-2 space-y-1 text-stone-700">
                <div className="flex justify-between">
                  <dt>Status</dt>
                  <dd className="font-semibold text-stone-900">
                    {formatPaymentStatusLabel(order.payment.status)}
                  </dd>
                </div>
                <div className="flex justify-between">
                  <dt>Authorized</dt>
                  <dd>{formatEur(order.payment.amount_authorized)}</dd>
                </div>
                <div className="flex justify-between">
                  <dt>Captured</dt>
                  <dd>{formatEur(order.payment.amount_captured)}</dd>
                </div>
                <div className="flex justify-between">
                  <dt>Refunded</dt>
                  <dd className="font-semibold text-stone-900">
                    {formatEur(order.payment.amount_refunded)}
                  </dd>
                </div>
                <div className="truncate pt-1 text-[11px] text-stone-500">
                  PI: {order.payment.stripe_payment_intent_id}
                </div>
                {order.payment.refunds.length > 0 ? (
                  <ul className="mt-2 space-y-1 border-t border-stone-200 pt-2">
                    {order.payment.refunds.map((refund) => (
                      <li key={refund.id} className="flex justify-between gap-2 text-[11px]">
                        <span className="truncate text-stone-700">{refund.reason}</span>
                        <span className="font-semibold text-stone-900">
                          {formatEur(refund.amount)} ({refund.status})
                        </span>
                      </li>
                    ))}
                  </ul>
                ) : null}
              </dl>
            ) : (
              <p className="mt-2 text-stone-500">No payment record created yet.</p>
            )}
          </div>
        </div>
      </Card>

      <Card className="p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-base font-semibold text-stone-900">
              Order Items &amp; Picking ({order.items.length})
            </h3>
            <p className="text-xs text-stone-600">
              {order.status === "PICKING"
                ? "Record full or partial picks, actual weight (grams), Out of Stock, or substitutions for Allow Similar items."
                : "Item picking controls unlock once order status is Picking."}
            </p>
          </div>
        </div>

        <div className="mt-3 overflow-x-auto">
          <table className="min-w-full divide-y divide-stone-200 text-left text-xs">
            <thead>
              <tr className="text-stone-500">
                <th className="py-2 pr-3 font-semibold">Item</th>
                <th className="py-2 px-3 font-semibold">Ordered</th>
                <th className="py-2 px-3 font-semibold">Pick State</th>
                <th className="py-2 px-3 font-semibold">Picked / Sub</th>
                <th className="py-2 px-3 font-semibold">Line Total</th>
                <th className="py-2 pl-3 font-semibold">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-stone-100">
              {order.items.map((item) => {
                const isPickingEditable =
                  order.status === "PICKING" && item.pick_status === "PENDING";
                const allowsSub = item.substitution_pref === "ALLOW_SIMILAR";
                return (
                  <tr key={item.id} className="align-top">
                    <td className="py-3 pr-3">
                      <p className="font-semibold text-stone-900">{item.product_name_snapshot}</p>
                      <p className="text-[11px] text-stone-500">
                        SKU: {item.sku_snapshot} • {formatEur(item.unit_price_incl_vat)} /{" "}
                        {item.pricing_unit} • Pref:{" "}
                        <span className="font-medium text-stone-700">
                          {allowsSub ? "Allow similar" : "Refund only"}
                        </span>
                      </p>
                      {item.substitution ? (
                        <div className="mt-1.5 rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-[11px] text-amber-950">
                          Substituted with{" "}
                          <span className="font-semibold">
                            {item.substitution.substitute_name_snapshot}
                          </span>{" "}
                          ({formatEur(item.substitution.substitute_unit_price)}; refund delta{" "}
                          {formatEur(item.substitution.refund_delta_eur)})
                        </div>
                      ) : null}
                      {partialPickItemId === item.id ? (
                        <div className="mt-2 rounded-lg border border-stone-200 bg-stone-50 p-2.5">
                          <div className="grid gap-2 sm:grid-cols-2">
                            <div>
                              <label
                                htmlFor={`picked-qty-${item.id}`}
                                className="block text-[11px] font-medium text-stone-700"
                              >
                                Picked quantity ({item.pricing_unit})
                              </label>
                              <input
                                id={`picked-qty-${item.id}`}
                                type="text"
                                value={pickedQtyInput}
                                onChange={(e) => setPickedQtyInput(e.target.value)}
                                placeholder={item.ordered_qty}
                                className="mt-1 w-full rounded border border-stone-300 bg-white px-2 py-1 text-xs"
                              />
                            </div>
                            {item.pricing_unit === "KG" ? (
                              <div>
                                <label
                                  htmlFor={`weight-grams-${item.id}`}
                                  className="block text-[11px] font-medium text-stone-700"
                                >
                                  Actual weight (grams)
                                </label>
                                <input
                                  id={`weight-grams-${item.id}`}
                                  type="number"
                                  min={1}
                                  value={actualWeightInput}
                                  onChange={(e) => setActualWeightInput(e.target.value)}
                                  placeholder="e.g. 950"
                                  className="mt-1 w-full rounded border border-stone-300 bg-white px-2 py-1 text-xs"
                                />
                              </div>
                            ) : null}
                          </div>
                          <div className="mt-2 flex gap-2">
                            <Button
                              type="button"
                              className="min-h-8 px-2.5 py-1 text-xs"
                              disabled={busyKey !== null}
                              onClick={() =>
                                void handlePickItem(item, "PICKED", {
                                  pickedQty: pickedQtyInput || item.ordered_qty,
                                  actualWeightGrams: actualWeightInput,
                                })
                              }
                            >
                              Save Partial / Weight
                            </Button>
                            <Button
                              type="button"
                              variant="ghost"
                              className="min-h-8 px-2.5 py-1 text-xs"
                              onClick={() => setPartialPickItemId(null)}
                            >
                              Cancel
                            </Button>
                          </div>
                        </div>
                      ) : null}

                      {subItemId === item.id ? (
                        <form
                          onSubmit={(e) => void handleSubmitSubstitution(e, item)}
                          className="mt-2 space-y-2 rounded-lg border border-amber-200 bg-amber-50/70 p-3"
                        >
                          <div className="flex flex-wrap items-end gap-2">
                            <div className="flex-1 min-w-[160px]">
                              <label
                                htmlFor={`sub-search-${item.id}`}
                                className="block text-[11px] font-medium text-stone-800"
                              >
                                Search in-stock substitute
                              </label>
                              <input
                                id={`sub-search-${item.id}`}
                                type="text"
                                value={subQuery}
                                onChange={(e) => setSubQuery(e.target.value)}
                                placeholder="Filter catalogue..."
                                className="mt-1 w-full rounded border border-stone-300 bg-white px-2 py-1 text-xs"
                              />
                            </div>
                            <Button
                              type="button"
                              variant="secondary"
                              className="min-h-8 px-2.5 py-1 text-xs"
                              disabled={subSearching}
                              onClick={() => void loadSubstituteCandidates(item.product_id, subQuery)}
                            >
                              {subSearching ? "Searching..." : "Search"}
                            </Button>
                          </div>

                          <div>
                            <label
                              htmlFor={`sub-select-${item.id}`}
                              className="block text-[11px] font-medium text-stone-800"
                            >
                              Substitute product
                            </label>
                            <select
                              id={`sub-select-${item.id}`}
                              value={selectedSubProductId}
                              onChange={(e) => setSelectedSubProductId(e.target.value)}
                              className="mt-1 w-full rounded border border-stone-300 bg-white px-2 py-1 text-xs"
                            >
                              {subCandidates.length === 0 ? (
                                <option value="">No in-stock products found</option>
                              ) : (
                                subCandidates.map((cand) => (
                                  <option key={cand.id} value={cand.id}>
                                    {cand.name} ({cand.sku}) — {formatEur(cand.price_incl_vat)} /{" "}
                                    {cand.unit_display_label}
                                  </option>
                                ))
                              )}
                            </select>
                          </div>

                          <div className="grid gap-2 sm:grid-cols-2">
                            <div>
                              <label
                                htmlFor={`sub-qty-${item.id}`}
                                className="block text-[11px] font-medium text-stone-800"
                              >
                                Substitute qty
                              </label>
                              <input
                                id={`sub-qty-${item.id}`}
                                type="text"
                                value={subQtyInput}
                                onChange={(e) => setSubQtyInput(e.target.value)}
                                className="mt-1 w-full rounded border border-stone-300 bg-white px-2 py-1 text-xs"
                              />
                            </div>
                            <div>
                              <label
                                htmlFor={`sub-reason-${item.id}`}
                                className="block text-[11px] font-medium text-stone-800"
                              >
                                Substitution reason
                              </label>
                              <input
                                id={`sub-reason-${item.id}`}
                                type="text"
                                value={subReasonInput}
                                onChange={(e) => setSubReasonInput(e.target.value)}
                                className="mt-1 w-full rounded border border-stone-300 bg-white px-2 py-1 text-xs"
                              />
                            </div>
                          </div>

                          <div className="flex gap-2">
                            <Button
                              type="submit"
                              className="min-h-8 px-2.5 py-1 text-xs"
                              disabled={busyKey !== null || !selectedSubProductId}
                            >
                              {busyKey === `sub-${item.id}`
                                ? "Applying..."
                                : "Apply Substitute"}
                            </Button>
                            <Button
                              type="button"
                              variant="ghost"
                              className="min-h-8 px-2.5 py-1 text-xs"
                              onClick={() => setSubItemId(null)}
                            >
                              Cancel
                            </Button>
                          </div>
                        </form>
                      ) : null}
                    </td>
                    <td className="py-3 px-3 whitespace-nowrap text-stone-700">
                      {item.ordered_qty} {item.pricing_unit}
                    </td>
                    <td className="py-3 px-3 whitespace-nowrap">
                      <Badge tone={pickStatusBadgeTone(item.pick_status)}>
                        {formatPickStatusLabel(item.pick_status)}
                      </Badge>
                    </td>
                    <td className="py-3 px-3 whitespace-nowrap text-stone-700">
                      {item.picked_qty ?? "—"}
                      {item.actual_weight_grams ? ` (${item.actual_weight_grams}g)` : ""}
                    </td>
                    <td className="py-3 px-3 whitespace-nowrap font-semibold text-stone-900">
                      {formatEur(item.line_total)}
                    </td>
                    <td className="py-3 pl-3">
                      {isPickingEditable ? (
                        <div className="flex flex-wrap gap-1.5">
                          <Button
                            type="button"
                            className="min-h-8 px-2.5 py-1 text-xs"
                            disabled={busyKey !== null}
                            onClick={() => void handlePickItem(item, "PICKED")}
                          >
                            Pick Full
                          </Button>
                          <Button
                            type="button"
                            variant="secondary"
                            className="min-h-8 px-2.5 py-1 text-xs"
                            disabled={busyKey !== null}
                            onClick={() => {
                              setSubItemId(null);
                              setPartialPickItemId(item.id);
                              setPickedQtyInput(item.ordered_qty);
                              setActualWeightInput("");
                            }}
                          >
                            Partial
                          </Button>
                          <Button
                            type="button"
                            variant="secondary"
                            className="min-h-8 px-2.5 py-1 text-xs"
                            disabled={busyKey !== null}
                            onClick={() => void handlePickItem(item, "OUT_OF_STOCK")}
                          >
                            Out of Stock
                          </Button>
                          {allowsSub ? (
                            <Button
                              type="button"
                              variant="secondary"
                              className="min-h-8 px-2.5 py-1 text-xs"
                              disabled={busyKey !== null}
                              onClick={() => openSubstituteEditor(item)}
                            >
                              Substitute
                            </Button>
                          ) : null}
                        </div>
                      ) : (
                        <span className="text-[11px] text-stone-500">
                          {order.status === "PICKING" ? "Resolved" : "Locked"}
                        </span>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </Card>

      <Card className="p-5">
        <h3 className="text-base font-semibold text-stone-900">
          Status Audit Trail ({order.status_history.length})
        </h3>
        <ul className="mt-3 space-y-2 text-xs">
          {order.status_history.map((entry) => (
            <li
              key={entry.id}
              className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-stone-200 bg-stone-50 px-3 py-2"
            >
              <div>
                <span className="font-semibold text-stone-900">
                  {entry.from_status
                    ? `${formatOrderStatusLabel(entry.from_status)} → ${formatOrderStatusLabel(entry.to_status)}`
                    : formatOrderStatusLabel(entry.to_status)}
                </span>
                {entry.reason ? (
                  <span className="ml-2 text-stone-600">({entry.reason})</span>
                ) : null}
              </div>
              <span className="text-stone-500">{formatDateTimeDublin(entry.created_at)}</span>
            </li>
          ))}
        </ul>
      </Card>
    </div>
  );
}
