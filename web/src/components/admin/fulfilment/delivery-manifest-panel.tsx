"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  deliveryStatusBadgeTone,
  formatDateTimeDublin,
  formatDeliveryStatusLabel,
  formatEur,
  formatOrderStatusLabel,
  formatSlotWindow,
  orderStatusBadgeTone,
  parseOpsBffError,
} from "@/components/admin/ops/ops-helpers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type {
  DeliveryFulfilmentStatus,
  DeliveryManifestItemResponse,
  DeliveryManifestListResponse,
  OrderDetailResponse,
  OrderStatus,
  SlotResponse,
} from "@/lib/ops/types";

export interface DeliveryManifestPanelProps {
  slots: SlotResponse[];
  onStatusMessage: (message: string | null) => void;
  onErrorMessage: (message: string | null) => void;
  onSessionExpired: () => void;
}

export function DeliveryManifestPanel({
  slots,
  onStatusMessage,
  onErrorMessage,
  onSessionExpired,
}: DeliveryManifestPanelProps) {
  const [items, setItems] = useState<DeliveryManifestItemResponse[]>([]);
  const [total, setTotal] = useState(0);
  const [slotFilter, setSlotFilter] = useState("");
  const [deliveryStatusFilter, setDeliveryStatusFilter] = useState<"" | DeliveryFulfilmentStatus>(
    "",
  );
  const [orderStatusFilter, setOrderStatusFilter] = useState<"" | OrderStatus>("");
  const [isLoading, setIsLoading] = useState(true);
  const [busyKey, setBusyKey] = useState<string | null>(null);

  const [dispatchOrderId, setDispatchOrderId] = useState<string | null>(null);
  const [driverNameInput, setDriverNameInput] = useState("");
  const [dispatchNoteInput, setDispatchNoteInput] = useState("");

  const [failOrderId, setFailOrderId] = useState<string | null>(null);
  const [failReasonInput, setFailReasonInput] = useState("Customer not available at door");

  const deliverySlots = slots.filter((slot) => slot.slot_type === "DELIVERY");

  const loadManifest = useCallback(
    async (opts: {
      slotId?: string;
      deliveryStatus?: "" | DeliveryFulfilmentStatus;
      orderStatus?: "" | OrderStatus;
    } = {}) => {
      setIsLoading(true);
      onErrorMessage(null);
      const sId = opts.slotId !== undefined ? opts.slotId : slotFilter;
      const dStatus = opts.deliveryStatus !== undefined ? opts.deliveryStatus : deliveryStatusFilter;
      const oStatus = opts.orderStatus !== undefined ? opts.orderStatus : orderStatusFilter;

      try {
        const params = new URLSearchParams({ limit: "50", offset: "0" });
        if (sId) {
          params.set("slot_id", sId);
        }
        if (dStatus) {
          params.set("delivery_status", dStatus);
        }
        if (oStatus) {
          params.set("order_status", oStatus);
        }
        const response = await fetch(`/api/admin/fulfilment/deliveries?${params.toString()}`, {
          method: "GET",
          credentials: "same-origin",
        });
        if (response.status === 401) {
          onSessionExpired();
          return;
        }
        if (!response.ok) {
          onErrorMessage(
            await parseOpsBffError(response, "Unable to load delivery manifest."),
          );
          return;
        }
        const data = (await response.json()) as DeliveryManifestListResponse;
        setItems(data.items);
        setTotal(data.total);
      } catch {
        onErrorMessage("Network error while loading delivery manifest.");
      } finally {
        setIsLoading(false);
      }
    },
    [deliveryStatusFilter, onErrorMessage, onSessionExpired, orderStatusFilter, slotFilter],
  );

  useEffect(() => {
    void loadManifest();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function handleFilterSubmit(e: FormEvent) {
    e.preventDefault();
    onStatusMessage(null);
    void loadManifest();
  }

  async function handleDispatchSubmit(e: FormEvent, order: DeliveryManifestItemResponse) {
    e.preventDefault();
    if (!driverNameInput.trim()) {
      onErrorMessage("Driver name is required before dispatching.");
      return;
    }
    setBusyKey(`dispatch-${order.order_id}`);
    onErrorMessage(null);
    onStatusMessage(null);
    try {
      const response = await fetch(
        `/api/admin/fulfilment/deliveries/${order.order_id}/dispatch`,
        {
          method: "PATCH",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            driver_name: driverNameInput.trim(),
            ...(dispatchNoteInput.trim() ? { note: dispatchNoteInput.trim() } : {}),
          }),
        },
      );
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        onErrorMessage(await parseOpsBffError(response, "Unable to dispatch delivery."));
        return;
      }
      const updated = (await response.json()) as OrderDetailResponse;
      const updatedDriver =
        updated.delivery_fulfilment?.driver_name ?? driverNameInput.trim();
      setItems((prev) =>
        prev.map((row) =>
          row.order_id === updated.id
            ? {
                ...row,
                order_status: updated.status,
                delivery_status: updated.delivery_fulfilment?.status ?? row.delivery_status,
                driver_name: updatedDriver,
                dispatched_at: updated.delivery_fulfilment?.dispatched_at ?? row.dispatched_at,
                delivered_at: updated.delivery_fulfilment?.delivered_at ?? row.delivered_at,
                attempt_count:
                  updated.delivery_fulfilment?.attempts?.length ?? row.attempt_count + 1,
              }
            : row,
        ),
      );
      setDispatchOrderId(null);
      setDriverNameInput("");
      setDispatchNoteInput("");
      onStatusMessage(
        `Dispatched ${updated.order_number} with driver ${updatedDriver}.`,
      );
    } catch {
      onErrorMessage("Network error while dispatching delivery.");
    } finally {
      setBusyKey(null);
    }
  }

  async function handleCompleteDelivery(
    order: DeliveryManifestItemResponse,
    outcome: "DELIVERED" | "FAILED",
    reason?: string,
  ) {
    setBusyKey(`complete-${order.order_id}-${outcome}`);
    onErrorMessage(null);
    onStatusMessage(null);
    try {
      const response = await fetch(
        `/api/admin/fulfilment/deliveries/${order.order_id}/complete`,
        {
          method: "PATCH",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            outcome,
            ...(reason?.trim() ? { reason: reason.trim() } : {}),
          }),
        },
      );
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        onErrorMessage(await parseOpsBffError(response, "Unable to complete delivery."));
        return;
      }
      const updated = (await response.json()) as OrderDetailResponse;
      setItems((prev) =>
        prev.map((row) =>
          row.order_id === updated.id
            ? {
                ...row,
                order_status: updated.status,
                delivery_status: updated.delivery_fulfilment?.status ?? row.delivery_status,
                driver_name: updated.delivery_fulfilment?.driver_name ?? row.driver_name,
                dispatched_at: updated.delivery_fulfilment?.dispatched_at ?? row.dispatched_at,
                delivered_at: updated.delivery_fulfilment?.delivered_at ?? row.delivered_at,
                attempt_count:
                  updated.delivery_fulfilment?.attempts?.length ?? row.attempt_count,
              }
            : row,
        ),
      );
      setFailOrderId(null);
      onStatusMessage(
        outcome === "DELIVERED"
          ? `Marked ${updated.order_number} as Delivered.`
          : `Recorded failed delivery attempt for ${updated.order_number}.`,
      );
    } catch {
      onErrorMessage("Network error while recording delivery outcome.");
    } finally {
      setBusyKey(null);
    }
  }

  return (
    <div className="space-y-4">
      <form
        onSubmit={handleFilterSubmit}
        className="grid gap-3 rounded-xl border border-stone-200 bg-stone-50 p-4 md:grid-cols-4"
      >
        <div>
          <label htmlFor="delivery-slot-filter" className="block text-xs font-medium text-stone-700">
            Delivery Slot
          </label>
          <select
            id="delivery-slot-filter"
            value={slotFilter}
            onChange={(e) => setSlotFilter(e.target.value)}
            className="mt-1 w-full rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900"
          >
            <option value="">All delivery slots</option>
            {deliverySlots.map((slot) => (
              <option key={slot.id} value={slot.id}>
                {formatSlotWindow(slot)} ({slot.reserved_count}/{slot.max_orders})
              </option>
            ))}
          </select>
        </div>

        <div>
          <label
            htmlFor="delivery-status-filter"
            className="block text-xs font-medium text-stone-700"
          >
            Delivery Status
          </label>
          <select
            id="delivery-status-filter"
            value={deliveryStatusFilter}
            onChange={(e) =>
              setDeliveryStatusFilter(e.target.value as "" | DeliveryFulfilmentStatus)
            }
            className="mt-1 w-full rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900"
          >
            <option value="">All delivery statuses</option>
            <option value="PENDING">Awaiting Dispatch</option>
            <option value="OUT_FOR_DELIVERY">Out for Delivery</option>
            <option value="DELIVERED">Delivered</option>
            <option value="FAILED">Delivery Failed</option>
          </select>
        </div>

        <div>
          <label
            htmlFor="delivery-order-status-filter"
            className="block text-xs font-medium text-stone-700"
          >
            Order Status
          </label>
          <select
            id="delivery-order-status-filter"
            value={orderStatusFilter}
            onChange={(e) => setOrderStatusFilter(e.target.value as "" | OrderStatus)}
            className="mt-1 w-full rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900"
          >
            <option value="">All order statuses</option>
            <option value="PACKED">Packed (Ready to Dispatch)</option>
            <option value="OUT_FOR_DELIVERY">Out for Delivery</option>
            <option value="DELIVERED">Delivered</option>
            <option value="PICKING">Picking</option>
            <option value="CONFIRMED">Confirmed</option>
          </select>
        </div>

        <div className="flex items-end gap-2">
          <Button type="submit" className="min-h-9 px-3 py-1.5 text-xs" disabled={isLoading}>
            Apply
          </Button>
          <Button
            type="button"
            variant="secondary"
            className="min-h-9 px-3 py-1.5 text-xs"
            disabled={isLoading}
            onClick={() => {
              onStatusMessage(null);
              void loadManifest();
            }}
          >
            Refresh
          </Button>
        </div>
      </form>

      <Card className="p-4">
        <div className="flex items-center justify-between">
          <h2 className="text-base font-semibold text-stone-900">
            Delivery Manifest ({total})
          </h2>
        </div>

        {isLoading ? (
          <p className="mt-4 text-sm text-stone-500">Loading delivery manifest...</p>
        ) : items.length === 0 ? (
          <p className="mt-4 text-sm text-stone-500">
            No delivery orders matched the selected filters.
          </p>
        ) : (
          <div className="mt-4 space-y-3">
            {items.map((item) => {
              const canDispatch =
                (item.order_status === "PACKED" && item.delivery_status === "PENDING") ||
                item.delivery_status === "FAILED";
              const canComplete = item.delivery_status === "OUT_FOR_DELIVERY";

              return (
                <div
                  key={item.order_id}
                  data-testid={`delivery-row-${item.order_number}`}
                  className="rounded-xl border border-stone-200 bg-white p-4"
                >
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        <Link
                          href={`/admin/orders?orderId=${item.order_id}`}
                          className="font-mono text-sm font-bold text-brand-700 hover:underline"
                        >
                          {item.order_number}
                        </Link>
                        <Badge tone={orderStatusBadgeTone(item.order_status)}>
                          {formatOrderStatusLabel(item.order_status)}
                        </Badge>
                        <Badge tone={deliveryStatusBadgeTone(item.delivery_status)}>
                          {formatDeliveryStatusLabel(item.delivery_status)}
                        </Badge>
                      </div>
                      <p className="mt-1 text-xs text-stone-600">
                        Slot: {formatSlotWindow(item.slot)} • {item.item_count} items •{" "}
                        <span className="font-semibold text-stone-900">
                          {formatEur(item.total_amount)}
                        </span>{" "}
                        • Attempts: {item.attempt_count}
                      </p>
                      <p className="mt-1 text-xs text-stone-700">
                        <span className="font-semibold">{item.recipient_name}</span> — {item.line_1}
                        {item.line_2 ? `, ${item.line_2}` : ""}, {item.city}, {item.county} (
                        {item.eircode}) • {item.phone}
                      </p>
                      {item.driver_name ? (
                        <p className="mt-1 text-xs text-stone-600">
                          Driver: <span className="font-semibold">{item.driver_name}</span>
                          {item.dispatched_at
                            ? ` • Dispatched ${formatDateTimeDublin(item.dispatched_at)}`
                            : ""}
                          {item.delivered_at
                            ? ` • Delivered ${formatDateTimeDublin(item.delivered_at)}`
                            : ""}
                        </p>
                      ) : null}
                    </div>

                    <div className="flex flex-wrap gap-2">
                      {canDispatch ? (
                        <Button
                          type="button"
                          className="min-h-9 px-3 py-1.5 text-xs"
                          disabled={busyKey !== null}
                          onClick={() => {
                            setFailOrderId(null);
                            setDispatchOrderId(item.order_id);
                            setDriverNameInput(item.driver_name ?? "");
                            setDispatchNoteInput("");
                          }}
                        >
                          {item.delivery_status === "FAILED" ? "Retry Dispatch" : "Dispatch Driver"}
                        </Button>
                      ) : null}

                      {canComplete ? (
                        <>
                          <Button
                            type="button"
                            className="min-h-9 px-3 py-1.5 text-xs"
                            disabled={busyKey !== null}
                            onClick={() => void handleCompleteDelivery(item, "DELIVERED")}
                          >
                            {busyKey === `complete-${item.order_id}-DELIVERED`
                              ? "Saving..."
                              : "Mark Delivered"}
                          </Button>
                          <Button
                            type="button"
                            variant="secondary"
                            className="min-h-9 px-3 py-1.5 text-xs"
                            disabled={busyKey !== null}
                            onClick={() => {
                              setDispatchOrderId(null);
                              setFailOrderId(item.order_id);
                            }}
                          >
                            Record Failed
                          </Button>
                        </>
                      ) : null}
                    </div>
                  </div>

                  {dispatchOrderId === item.order_id ? (
                    <form
                      onSubmit={(e) => void handleDispatchSubmit(e, item)}
                      className="mt-3 grid gap-2 rounded-lg border border-stone-200 bg-stone-50 p-3 sm:grid-cols-3 sm:items-end"
                    >
                      <div>
                        <label
                          htmlFor={`driver-${item.order_id}`}
                          className="block text-xs font-medium text-stone-700"
                        >
                          Driver Name
                        </label>
                        <input
                          id={`driver-${item.order_id}`}
                          type="text"
                          required
                          value={driverNameInput}
                          onChange={(e) => setDriverNameInput(e.target.value)}
                          placeholder="e.g. Aoife Murphy"
                          className="mt-1 w-full rounded border border-stone-300 bg-white px-2.5 py-1.5 text-sm"
                        />
                      </div>
                      <div>
                        <label
                          htmlFor={`dispatch-note-${item.order_id}`}
                          className="block text-xs font-medium text-stone-700"
                        >
                          Dispatch Note
                        </label>
                        <input
                          id={`dispatch-note-${item.order_id}`}
                          type="text"
                          value={dispatchNoteInput}
                          onChange={(e) => setDispatchNoteInput(e.target.value)}
                          placeholder="Van 2 route..."
                          className="mt-1 w-full rounded border border-stone-300 bg-white px-2.5 py-1.5 text-sm"
                        />
                      </div>
                      <div className="flex gap-2">
                        <Button
                          type="submit"
                          className="min-h-9 px-3 py-1.5 text-xs"
                          disabled={busyKey !== null}
                        >
                          Confirm Dispatch
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          className="min-h-9 px-3 py-1.5 text-xs"
                          onClick={() => setDispatchOrderId(null)}
                        >
                          Cancel
                        </Button>
                      </div>
                    </form>
                  ) : null}

                  {failOrderId === item.order_id ? (
                    <div className="mt-3 flex flex-col gap-2 rounded-lg border border-red-200 bg-red-50 p-3 sm:flex-row sm:items-end">
                      <div className="flex-1">
                        <label
                          htmlFor={`fail-reason-${item.order_id}`}
                          className="block text-xs font-medium text-red-900"
                        >
                          Failure Reason
                        </label>
                        <input
                          id={`fail-reason-${item.order_id}`}
                          type="text"
                          value={failReasonInput}
                          onChange={(e) => setFailReasonInput(e.target.value)}
                          className="mt-1 w-full rounded border border-red-300 bg-white px-2.5 py-1.5 text-sm"
                        />
                      </div>
                      <div className="flex gap-2">
                        <Button
                          type="button"
                          className="min-h-9 px-3 py-1.5 text-xs"
                          disabled={busyKey !== null}
                          onClick={() => void handleCompleteDelivery(item, "FAILED", failReasonInput)}
                        >
                          Save Failed Attempt
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          className="min-h-9 px-3 py-1.5 text-xs"
                          onClick={() => setFailOrderId(null)}
                        >
                          Cancel
                        </Button>
                      </div>
                    </div>
                  ) : null}
                </div>
              );
            })}
          </div>
        )}
      </Card>
    </div>
  );
}
