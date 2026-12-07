"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  collectionStatusBadgeTone,
  formatCollectionStatusLabel,
  formatDateTimeDublin,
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
  CollectionFulfilmentStatus,
  CollectionQueueItemResponse,
  CollectionQueueListResponse,
  OrderDetailResponse,
  OrderStatus,
  SlotResponse,
} from "@/lib/ops/types";

export interface CollectionsDeskPanelProps {
  slots: SlotResponse[];
  onStatusMessage: (message: string | null) => void;
  onErrorMessage: (message: string | null) => void;
  onSessionExpired: () => void;
}

export function CollectionsDeskPanel({
  slots,
  onStatusMessage,
  onErrorMessage,
  onSessionExpired,
}: CollectionsDeskPanelProps) {
  const [items, setItems] = useState<CollectionQueueItemResponse[]>([]);
  const [total, setTotal] = useState(0);
  const [pickupSearch, setPickupSearch] = useState("");
  const [slotFilter, setSlotFilter] = useState("");
  const [collectionStatusFilter, setCollectionStatusFilter] = useState<
    "" | CollectionFulfilmentStatus
  >("");
  const [orderStatusFilter, setOrderStatusFilter] = useState<"" | OrderStatus>("");
  const [isLoading, setIsLoading] = useState(true);
  const [busyKey, setBusyKey] = useState<string | null>(null);

  const [readyOrderId, setReadyOrderId] = useState<string | null>(null);
  const [stagingZoneInput, setStagingZoneInput] = useState("");
  const [readyNoteInput, setReadyNoteInput] = useState("");

  const [collectOrderId, setCollectOrderId] = useState<string | null>(null);
  const [verifyCodeInput, setVerifyCodeInput] = useState("");
  const [collectNoteInput, setCollectNoteInput] = useState("");

  const collectionSlots = slots.filter((slot) => slot.slot_type === "COLLECTION");

  const loadCollections = useCallback(async () => {
    setIsLoading(true);
    onErrorMessage(null);
    try {
      const params = new URLSearchParams({ limit: "50", offset: "0" });
      if (pickupSearch.trim()) {
        params.set("pickup_code", pickupSearch.trim());
      }
      if (slotFilter) {
        params.set("slot_id", slotFilter);
      }
      if (collectionStatusFilter) {
        params.set("collection_status", collectionStatusFilter);
      }
      if (orderStatusFilter) {
        params.set("order_status", orderStatusFilter);
      }
      const response = await fetch(`/api/admin/fulfilment/collections?${params.toString()}`, {
        method: "GET",
        credentials: "same-origin",
      });
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        onErrorMessage(await parseOpsBffError(response, "Unable to load collection queue."));
        return;
      }
      const data = (await response.json()) as CollectionQueueListResponse;
      setItems(data.items);
      setTotal(data.total);
    } catch {
      onErrorMessage("Network error while loading Click & Collect queue.");
    } finally {
      setIsLoading(false);
    }
  }, [
    collectionStatusFilter,
    onErrorMessage,
    onSessionExpired,
    orderStatusFilter,
    pickupSearch,
    slotFilter,
  ]);

  useEffect(() => {
    void loadCollections();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function handleFilterSubmit(e: FormEvent) {
    e.preventDefault();
    onStatusMessage(null);
    void loadCollections();
  }

  async function handleReadySubmit(e: FormEvent, item: CollectionQueueItemResponse) {
    e.preventDefault();
    if (!stagingZoneInput.trim()) {
      onErrorMessage("Staging zone is required before marking Ready for Pickup.");
      return;
    }
    setBusyKey(`ready-${item.order_id}`);
    onErrorMessage(null);
    onStatusMessage(null);
    try {
      const response = await fetch(
        `/api/admin/fulfilment/collections/${item.order_id}/ready`,
        {
          method: "PATCH",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            staging_zone: stagingZoneInput.trim(),
            ...(readyNoteInput.trim() ? { note: readyNoteInput.trim() } : {}),
          }),
        },
      );
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        onErrorMessage(await parseOpsBffError(response, "Unable to mark order ready."));
        return;
      }
      const updated = (await response.json()) as OrderDetailResponse;
      const updatedZone =
        updated.collection_fulfilment?.staging_zone ?? stagingZoneInput.trim();
      setItems((prev) =>
        prev.map((row) =>
          row.order_id === updated.id
            ? {
                ...row,
                order_status: updated.status,
                collection_status:
                  updated.collection_fulfilment?.status ?? row.collection_status,
                staging_zone: updatedZone,
                ready_at: updated.collection_fulfilment?.ready_at ?? row.ready_at,
                collected_at: updated.collection_fulfilment?.collected_at ?? row.collected_at,
                verified_by_user_id:
                  updated.collection_fulfilment?.verified_by_user_id ??
                  row.verified_by_user_id,
              }
            : row,
        ),
      );
      setReadyOrderId(null);
      setStagingZoneInput("");
      setReadyNoteInput("");
      onStatusMessage(
        `${updated.order_number} staged at ${updatedZone} and Ready for Pickup.`,
      );
    } catch {
      onErrorMessage("Network error while staging collection order.");
    } finally {
      setBusyKey(null);
    }
  }

  async function handleCollectSubmit(e: FormEvent, item: CollectionQueueItemResponse) {
    e.preventDefault();
    if (!verifyCodeInput.trim()) {
      onErrorMessage("Please enter the customer's pickup verification code.");
      return;
    }
    setBusyKey(`collect-${item.order_id}`);
    onErrorMessage(null);
    onStatusMessage(null);
    try {
      const response = await fetch(
        `/api/admin/fulfilment/collections/${item.order_id}/collect`,
        {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            pickup_code: verifyCodeInput.trim(),
            ...(collectNoteInput.trim() ? { note: collectNoteInput.trim() } : {}),
          }),
        },
      );
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        onErrorMessage(await parseOpsBffError(response, "Unable to verify pickup handover."));
        return;
      }
      const updated = (await response.json()) as OrderDetailResponse;
      setItems((prev) =>
        prev.map((row) =>
          row.order_id === updated.id
            ? {
                ...row,
                order_status: updated.status,
                collection_status:
                  updated.collection_fulfilment?.status ?? row.collection_status,
                staging_zone: updated.collection_fulfilment?.staging_zone ?? row.staging_zone,
                ready_at: updated.collection_fulfilment?.ready_at ?? row.ready_at,
                collected_at: updated.collection_fulfilment?.collected_at ?? row.collected_at,
                verified_by_user_id:
                  updated.collection_fulfilment?.verified_by_user_id ??
                  row.verified_by_user_id,
              }
            : row,
        ),
      );
      setCollectOrderId(null);
      setVerifyCodeInput("");
      setCollectNoteInput("");
      onStatusMessage(`Handover completed for ${updated.order_number}.`);
    } catch {
      onErrorMessage("Network error while completing collection handover.");
    } finally {
      setBusyKey(null);
    }
  }

  return (
    <div className="space-y-4">
      <form
        onSubmit={handleFilterSubmit}
        className="grid gap-3 rounded-xl border border-stone-200 bg-stone-50 p-4 md:grid-cols-5"
      >
        <div>
          <label
            htmlFor="collection-pickup-search"
            className="block text-xs font-medium text-stone-700"
          >
            Pickup Code
          </label>
          <input
            id="collection-pickup-search"
            type="search"
            value={pickupSearch}
            onChange={(e) => setPickupSearch(e.target.value)}
            placeholder="e.g. AB12CD"
            className="mt-1 w-full rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900"
          />
        </div>

        <div>
          <label
            htmlFor="collection-slot-filter"
            className="block text-xs font-medium text-stone-700"
          >
            Collection Slot
          </label>
          <select
            id="collection-slot-filter"
            value={slotFilter}
            onChange={(e) => setSlotFilter(e.target.value)}
            className="mt-1 w-full rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900"
          >
            <option value="">All collection slots</option>
            {collectionSlots.map((slot) => (
              <option key={slot.id} value={slot.id}>
                {formatSlotWindow(slot)} ({slot.reserved_count}/{slot.max_orders})
              </option>
            ))}
          </select>
        </div>

        <div>
          <label
            htmlFor="collection-status-filter"
            className="block text-xs font-medium text-stone-700"
          >
            Staging Status
          </label>
          <select
            id="collection-status-filter"
            value={collectionStatusFilter}
            onChange={(e) =>
              setCollectionStatusFilter(e.target.value as "" | CollectionFulfilmentStatus)
            }
            className="mt-1 w-full rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900"
          >
            <option value="">All staging statuses</option>
            <option value="STAGING">Staging</option>
            <option value="READY">Ready for Pickup</option>
            <option value="COLLECTED">Collected</option>
          </select>
        </div>

        <div>
          <label
            htmlFor="collection-order-status-filter"
            className="block text-xs font-medium text-stone-700"
          >
            Order Status
          </label>
          <select
            id="collection-order-status-filter"
            value={orderStatusFilter}
            onChange={(e) => setOrderStatusFilter(e.target.value as "" | OrderStatus)}
            className="mt-1 w-full rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900"
          >
            <option value="">All order statuses</option>
            <option value="PACKED">Packed</option>
            <option value="READY_FOR_COLLECTION">Ready for Collection</option>
            <option value="COLLECTED">Collected</option>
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
              void loadCollections();
            }}
          >
            Refresh
          </Button>
        </div>
      </form>

      <Card className="p-4">
        <h2 className="text-base font-semibold text-stone-900">
          Click &amp; Collect Desk ({total})
        </h2>

        {isLoading ? (
          <p className="mt-4 text-sm text-stone-500">Loading Click &amp; Collect queue...</p>
        ) : items.length === 0 ? (
          <p className="mt-4 text-sm text-stone-500">
            No collection orders matched the selected filters.
          </p>
        ) : (
          <div className="mt-4 space-y-3">
            {items.map((item) => {
              const canMarkReady =
                item.order_status === "PACKED" && item.collection_status === "STAGING";
              const canHandover = item.collection_status === "READY";

              return (
                <div
                  key={item.order_id}
                  data-testid={`collection-row-${item.order_number}`}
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
                        <Badge tone={collectionStatusBadgeTone(item.collection_status)}>
                          {formatCollectionStatusLabel(item.collection_status)}
                        </Badge>
                      </div>
                      <p className="mt-1 text-xs text-stone-600">
                        Slot: {formatSlotWindow(item.slot)} • {item.item_count} items •{" "}
                        <span className="font-semibold text-stone-900">
                          {formatEur(item.total_amount)}
                        </span>
                      </p>
                      <p className="mt-1 text-xs text-stone-700">
                        Pickup Code:{" "}
                        <span className="font-mono font-bold text-stone-900">
                          {item.pickup_code}
                        </span>
                        {item.staging_zone ? ` • Zone: ${item.staging_zone}` : ""}
                        {item.customer_name ? ` • ${item.customer_name}` : ""}
                        {item.customer_phone ? ` (${item.customer_phone})` : ""}
                      </p>
                      {item.ready_at || item.collected_at ? (
                        <p className="mt-1 text-[11px] text-stone-500">
                          {item.ready_at ? `Ready ${formatDateTimeDublin(item.ready_at)}` : ""}
                          {item.collected_at
                            ? ` • Collected ${formatDateTimeDublin(item.collected_at)}`
                            : ""}
                        </p>
                      ) : null}
                    </div>

                    <div className="flex flex-wrap gap-2">
                      {canMarkReady ? (
                        <Button
                          type="button"
                          className="min-h-9 px-3 py-1.5 text-xs"
                          disabled={busyKey !== null}
                          onClick={() => {
                            setCollectOrderId(null);
                            setReadyOrderId(item.order_id);
                            setStagingZoneInput(item.staging_zone ?? "");
                            setReadyNoteInput("");
                          }}
                        >
                          Mark Ready
                        </Button>
                      ) : null}

                      {canHandover ? (
                        <Button
                          type="button"
                          className="min-h-9 px-3 py-1.5 text-xs"
                          disabled={busyKey !== null}
                          onClick={() => {
                            setReadyOrderId(null);
                            setCollectOrderId(item.order_id);
                            setVerifyCodeInput("");
                            setCollectNoteInput("");
                          }}
                        >
                          Complete Handover
                        </Button>
                      ) : null}
                    </div>
                  </div>

                  {readyOrderId === item.order_id ? (
                    <form
                      onSubmit={(e) => void handleReadySubmit(e, item)}
                      className="mt-3 grid gap-2 rounded-lg border border-stone-200 bg-stone-50 p-3 sm:grid-cols-3 sm:items-end"
                    >
                      <div>
                        <label
                          htmlFor={`staging-zone-${item.order_id}`}
                          className="block text-xs font-medium text-stone-700"
                        >
                          Staging Zone
                        </label>
                        <input
                          id={`staging-zone-${item.order_id}`}
                          type="text"
                          required
                          value={stagingZoneInput}
                          onChange={(e) => setStagingZoneInput(e.target.value)}
                          placeholder="e.g. Chilled-A2"
                          className="mt-1 w-full rounded border border-stone-300 bg-white px-2.5 py-1.5 text-sm"
                        />
                      </div>
                      <div>
                        <label
                          htmlFor={`ready-note-${item.order_id}`}
                          className="block text-xs font-medium text-stone-700"
                        >
                          Staging Note
                        </label>
                        <input
                          id={`ready-note-${item.order_id}`}
                          type="text"
                          value={readyNoteInput}
                          onChange={(e) => setReadyNoteInput(e.target.value)}
                          placeholder="2 totes..."
                          className="mt-1 w-full rounded border border-stone-300 bg-white px-2.5 py-1.5 text-sm"
                        />
                      </div>
                      <div className="flex gap-2">
                        <Button
                          type="submit"
                          className="min-h-9 px-3 py-1.5 text-xs"
                          disabled={busyKey !== null}
                        >
                          Confirm Ready
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          className="min-h-9 px-3 py-1.5 text-xs"
                          onClick={() => setReadyOrderId(null)}
                        >
                          Cancel
                        </Button>
                      </div>
                    </form>
                  ) : null}

                  {collectOrderId === item.order_id ? (
                    <form
                      onSubmit={(e) => void handleCollectSubmit(e, item)}
                      className="mt-3 grid gap-2 rounded-lg border border-brand-200 bg-brand-50/60 p-3 sm:grid-cols-3 sm:items-end"
                    >
                      <div>
                        <label
                          htmlFor={`verify-code-${item.order_id}`}
                          className="block text-xs font-medium text-stone-800"
                        >
                          Verify Customer Pickup Code
                        </label>
                        <input
                          id={`verify-code-${item.order_id}`}
                          type="text"
                          required
                          value={verifyCodeInput}
                          onChange={(e) => setVerifyCodeInput(e.target.value)}
                          placeholder="Enter pickup code"
                          className="mt-1 w-full rounded border border-stone-300 bg-white px-2.5 py-1.5 font-mono text-sm uppercase"
                        />
                      </div>
                      <div>
                        <label
                          htmlFor={`collect-note-${item.order_id}`}
                          className="block text-xs font-medium text-stone-800"
                        >
                          Handover Note
                        </label>
                        <input
                          id={`collect-note-${item.order_id}`}
                          type="text"
                          value={collectNoteInput}
                          onChange={(e) => setCollectNoteInput(e.target.value)}
                          placeholder="ID checked / customer collected"
                          className="mt-1 w-full rounded border border-stone-300 bg-white px-2.5 py-1.5 text-sm"
                        />
                      </div>
                      <div className="flex gap-2">
                        <Button
                          type="submit"
                          className="min-h-9 px-3 py-1.5 text-xs"
                          disabled={busyKey !== null}
                        >
                          Verify &amp; Handover
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          className="min-h-9 px-3 py-1.5 text-xs"
                          onClick={() => setCollectOrderId(null)}
                        >
                          Cancel
                        </Button>
                      </div>
                    </form>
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
