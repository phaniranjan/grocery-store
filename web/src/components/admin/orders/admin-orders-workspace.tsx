"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { AdminPortalHeader } from "@/components/admin/admin-session-gate";
import {
  formatDateTimeDublin,
  formatEur,
  formatFulfilmentTypeLabel,
  formatOrderStatusLabel,
  formatSlotWindow,
  orderStatusBadgeTone,
  parseOpsBffError,
} from "@/components/admin/ops/ops-helpers";
import { OrderDetailPanel } from "@/components/admin/orders/order-detail-panel";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type { AuthenticatedUser } from "@/lib/auth/roles";
import type {
  FulfilmentType,
  OrderDetailResponse,
  OrderListResponse,
  OrderStatus,
  OrderSummaryResponse,
} from "@/lib/ops/types";

const ORDER_STATUS_OPTIONS: ReadonlyArray<{ value: "" | OrderStatus; label: string }> = [
  { value: "", label: "All statuses" },
  { value: "CONFIRMED", label: "Confirmed (To Pick)" },
  { value: "PICKING", label: "Picking" },
  { value: "PACKED", label: "Packed" },
  { value: "OUT_FOR_DELIVERY", label: "Out for Delivery" },
  { value: "READY_FOR_COLLECTION", label: "Ready for Collection" },
  { value: "DELIVERED", label: "Delivered" },
  { value: "COLLECTED", label: "Collected" },
  { value: "CANCELLED", label: "Cancelled" },
  { value: "PENDING_PAYMENT", label: "Pending Payment" },
];

export interface AdminOrdersWorkspaceProps {
  user: AuthenticatedUser;
  initialOrderId?: string;
}

export function AdminOrdersWorkspace({ user, initialOrderId }: AdminOrdersWorkspaceProps) {
  const router = useRouter();
  const routerRef = useRef(router);
  routerRef.current = router;

  const [orders, setOrders] = useState<OrderSummaryResponse[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const limit = 20;

  const [searchInput, setSearchInput] = useState("");
  const [statusFilter, setStatusFilter] = useState<"" | OrderStatus>("");
  const [fulfilmentFilter, setFulfilmentFilter] = useState<"" | FulfilmentType>("");

  const [selectedOrderId, setSelectedOrderId] = useState<string | null>(initialOrderId ?? null);
  const [selectedOrder, setSelectedOrder] = useState<OrderDetailResponse | null>(null);
  const [isLoadingList, setIsLoadingList] = useState(true);
  const [isLoadingDetail, setIsLoadingDetail] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [statusBanner, setStatusBanner] = useState<string | null>(null);

  const handleSessionExpired = useCallback(() => {
    routerRef.current.replace("/admin/login?reason=session_expired");
  }, []);

  const loadOrderDetail = useCallback(
    async (orderId: string) => {
      setIsLoadingDetail(true);
      setErrorMessage(null);
      try {
        const response = await fetch(`/api/admin/orders/${orderId}`, {
          method: "GET",
          credentials: "same-origin",
        });
        if (response.status === 401) {
          handleSessionExpired();
          return;
        }
        if (!response.ok) {
          setErrorMessage(await parseOpsBffError(response, "Unable to load order details."));
          return;
        }
        const detail = (await response.json()) as OrderDetailResponse;
        setSelectedOrder(detail);
      } catch {
        setErrorMessage("Network error while loading order details.");
      } finally {
        setIsLoadingDetail(false);
      }
    },
    [handleSessionExpired],
  );

  const loadOrders = useCallback(
    async (opts: {
      q?: string;
      status?: "" | OrderStatus;
      fulfilment?: "" | FulfilmentType;
      nextOffset?: number;
      preferredOrderId?: string | null;
    } = {}) => {
      setIsLoadingList(true);
      setErrorMessage(null);
      const q = opts.q !== undefined ? opts.q : searchInput;
      const status = opts.status !== undefined ? opts.status : statusFilter;
      const fulfilment = opts.fulfilment !== undefined ? opts.fulfilment : fulfilmentFilter;
      const nextOffset = opts.nextOffset !== undefined ? opts.nextOffset : offset;

      try {
        const params = new URLSearchParams({
          limit: String(limit),
          offset: String(nextOffset),
        });
        if (q.trim()) {
          params.set("q", q.trim());
        }
        if (status) {
          params.set("status", status);
        }
        if (fulfilment) {
          params.set("fulfilment_type", fulfilment);
        }
        const response = await fetch(`/api/admin/orders?${params.toString()}`, {
          method: "GET",
          credentials: "same-origin",
        });
        if (response.status === 401) {
          handleSessionExpired();
          return;
        }
        if (!response.ok) {
          setErrorMessage(await parseOpsBffError(response, "Unable to load orders queue."));
          return;
        }
        const data = (await response.json()) as OrderListResponse;
        setOrders(data.items);
        setTotal(data.total);
        setOffset(nextOffset);

        const targetId =
          opts.preferredOrderId !== undefined ? opts.preferredOrderId : selectedOrderId;
        const resolvedId =
          targetId && data.items.some((row) => row.id === targetId)
            ? targetId
            : data.items[0]?.id ?? null;

        setSelectedOrderId(resolvedId);
        if (resolvedId) {
          void loadOrderDetail(resolvedId);
        } else {
          setSelectedOrder(null);
        }
      } catch {
        setErrorMessage("Network error while loading orders queue.");
      } finally {
        setIsLoadingList(false);
      }
    },
    [
      fulfilmentFilter,
      handleSessionExpired,
      loadOrderDetail,
      offset,
      searchInput,
      selectedOrderId,
      statusFilter,
    ],
  );

  useEffect(() => {
    const queryOrderId =
      typeof window !== "undefined"
        ? new URLSearchParams(window.location.search).get("orderId")
        : null;
    void loadOrders({ preferredOrderId: initialOrderId ?? queryOrderId ?? null });
    // Run once on initial mount using initial props or URL query parameter
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function handleFilterSubmit(e: FormEvent) {
    e.preventDefault();
    setStatusBanner(null);
    void loadOrders({ nextOffset: 0, preferredOrderId: null });
  }

  function handleClearFilters() {
    setSearchInput("");
    setStatusFilter("");
    setFulfilmentFilter("");
    setStatusBanner(null);
    void loadOrders({ q: "", status: "", fulfilment: "", nextOffset: 0, preferredOrderId: null });
  }

  function handleSelectOrder(orderId: string) {
    setStatusBanner(null);
    setSelectedOrderId(orderId);
    void loadOrderDetail(orderId);
  }

  function handleOrderUpdated(updated: OrderDetailResponse, message: string) {
    setSelectedOrder(updated);
    setSelectedOrderId(updated.id);
    setStatusBanner(message);
    setOrders((prev) =>
      prev.map((summary) =>
        summary.id === updated.id
          ? {
              ...summary,
              status: updated.status,
              total_amount: updated.total_amount,
              subtotal_incl_vat: updated.subtotal_incl_vat,
              discount_amount: updated.discount_amount,
              vat_total: updated.vat_total,
              updated_at: updated.updated_at,
              version: updated.version,
            }
          : summary,
      ),
    );
  }

  const pageStart = total === 0 ? 0 : offset + 1;
  const pageEnd = Math.min(total, offset + orders.length);

  return (
    <div className="space-y-6">
      <Card className="p-6 sm:p-8">
        <AdminPortalHeader
          user={user}
          showLogout={false}
          title="Orders & Picking Queue"
          subtitle="Search customer orders, inspect Irish VAT and payment state, manage picking and substitutions, and control order status transitions."
        />

        <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
          <p className="text-xs text-stone-600">
            Showing {pageStart}–{pageEnd} of {total} order{total === 1 ? "" : "s"}.
          </p>
          <div className="flex flex-wrap gap-2">
            <Link
              href="/admin/fulfilment"
              className="inline-flex min-h-9 items-center justify-center rounded-lg border border-stone-300 bg-white px-3.5 py-2 text-xs font-semibold text-stone-900 hover:bg-stone-50"
            >
              Fulfilment &amp; Dispatch
            </Link>
            <Button
              type="button"
              variant="secondary"
              className="min-h-9 px-3 py-1.5 text-xs"
              disabled={isLoadingList}
              onClick={() => {
                setStatusBanner(null);
                void loadOrders();
              }}
            >
              Refresh Queue
            </Button>
          </div>
        </div>

        <form
          onSubmit={handleFilterSubmit}
          className="mt-4 grid gap-3 rounded-xl border border-stone-200 bg-stone-50 p-4 md:grid-cols-4"
        >
          <div>
            <label htmlFor="orders-search" className="block text-xs font-medium text-stone-700">
              Search Order Number
            </label>
            <input
              id="orders-search"
              type="search"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder="e.g. ORD-2026..."
              className="mt-1 w-full rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900"
            />
          </div>

          <div>
            <label
              htmlFor="orders-status-filter"
              className="block text-xs font-medium text-stone-700"
            >
              Status
            </label>
            <select
              id="orders-status-filter"
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value as "" | OrderStatus)}
              className="mt-1 w-full rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900"
            >
              {ORDER_STATUS_OPTIONS.map((opt) => (
                <option key={opt.label} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label
              htmlFor="orders-fulfilment-filter"
              className="block text-xs font-medium text-stone-700"
            >
              Fulfilment
            </label>
            <select
              id="orders-fulfilment-filter"
              value={fulfilmentFilter}
              onChange={(e) => setFulfilmentFilter(e.target.value as "" | FulfilmentType)}
              className="mt-1 w-full rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900"
            >
              <option value="">All fulfilment types</option>
              <option value="DELIVERY">Home Delivery</option>
              <option value="COLLECTION">Click &amp; Collect</option>
            </select>
          </div>

          <div className="flex items-end gap-2">
            <Button
              type="submit"
              className="min-h-9 px-3.5 py-1.5 text-xs"
              disabled={isLoadingList}
            >
              Filter
            </Button>
            <Button
              type="button"
              variant="ghost"
              className="min-h-9 px-3 py-1.5 text-xs"
              disabled={isLoadingList}
              onClick={handleClearFilters}
            >
              Clear
            </Button>
          </div>
        </form>

        {statusBanner ? (
          <div
            role="status"
            className="mt-4 rounded-lg border border-brand-200 bg-brand-50 px-4 py-3 text-sm font-medium text-brand-900"
          >
            {statusBanner}
          </div>
        ) : null}

        {errorMessage ? (
          <div
            role="alert"
            className="mt-4 rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800"
          >
            {errorMessage}
          </div>
        ) : null}
      </Card>

      <div className="grid gap-6 lg:grid-cols-12">
        <div className="space-y-3 lg:col-span-4">
          <Card className="p-4">
            <h2 className="text-sm font-semibold text-stone-900">Orders List</h2>
            {isLoadingList ? (
              <p className="mt-4 text-sm text-stone-500">Loading orders...</p>
            ) : orders.length === 0 ? (
              <p className="mt-4 text-sm text-stone-500">No orders matched the current filters.</p>
            ) : (
              <ul className="mt-3 space-y-2">
                {orders.map((row) => {
                  const selected = row.id === selectedOrderId;
                  return (
                    <li key={row.id}>
                      <button
                        type="button"
                        onClick={() => handleSelectOrder(row.id)}
                        className={
                          selected
                            ? "w-full rounded-xl border border-brand-600 bg-brand-50/70 p-3 text-left transition"
                            : "w-full rounded-xl border border-stone-200 bg-white p-3 text-left transition hover:border-stone-300 hover:bg-stone-50"
                        }
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-mono text-xs font-bold text-stone-900">
                            {row.order_number}
                          </span>
                          <Badge tone={orderStatusBadgeTone(row.status)}>
                            {formatOrderStatusLabel(row.status)}
                          </Badge>
                        </div>
                        <div className="mt-1.5 flex items-center justify-between text-xs text-stone-600">
                          <span>
                            {formatFulfilmentTypeLabel(row.fulfilment_type)} • {row.item_count}{" "}
                            item{row.item_count === 1 ? "" : "s"}
                          </span>
                          <span className="font-semibold text-stone-900">
                            {formatEur(row.total_amount)}
                          </span>
                        </div>
                        <p className="mt-1 text-[11px] text-stone-500">
                          {formatSlotWindow(row.slot)} • {formatDateTimeDublin(row.created_at)}
                        </p>
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}

            {total > limit ? (
              <div className="mt-4 flex items-center justify-between border-t border-stone-200 pt-3">
                <Button
                  type="button"
                  variant="secondary"
                  className="min-h-9 px-3 py-1.5 text-xs"
                  disabled={offset === 0 || isLoadingList}
                  onClick={() => {
                    setStatusBanner(null);
                    void loadOrders({ nextOffset: Math.max(0, offset - limit) });
                  }}
                >
                  Previous
                </Button>
                <Button
                  type="button"
                  variant="secondary"
                  className="min-h-9 px-3 py-1.5 text-xs"
                  disabled={offset + limit >= total || isLoadingList}
                  onClick={() => {
                    setStatusBanner(null);
                    void loadOrders({ nextOffset: offset + limit });
                  }}
                >
                  Next
                </Button>
              </div>
            ) : null}
          </Card>
        </div>

        <div className="lg:col-span-8">
          {isLoadingDetail ? (
            <Card className="p-6 text-sm text-stone-600">Loading order details...</Card>
          ) : selectedOrder ? (
            <OrderDetailPanel
              order={selectedOrder}
              userRole={user.role}
              onOrderUpdated={handleOrderUpdated}
              onSessionExpired={handleSessionExpired}
            />
          ) : (
            <Card className="p-6 text-sm text-stone-600">
              Select an order from the queue to inspect items, payment summary, and picking controls.
            </Card>
          )}
        </div>
      </div>
    </div>
  );
}
