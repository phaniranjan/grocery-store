"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { hasPositiveDecimal, formatEur } from "@/components/storefront/catalogue-helpers";
import { useOptionalStorefrontCart } from "@/components/storefront/cart-provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { formatSlotDateHeading, formatSlotTimeWindow } from "@/lib/checkout/helpers";
import {
  DEFAULT_ORDERS_PAGE_SIZE,
  formatFulfilmentLabel,
  formatOrderDateTime,
  formatOrderStatusLabel,
  getOrderStatusTone,
  readOrderBffErrorMessage,
} from "@/lib/orders/helpers";
import type { OrderListResponse } from "@/lib/orders/types";

export function OrdersListWorkspace() {
  const cartContext = useOptionalStorefrontCart();
  const authStatus = cartContext?.authStatus ?? "authenticated";

  const [offset, setOffset] = useState(0);
  const [orderPage, setOrderPage] = useState<OrderListResponse | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [unauthorized, setUnauthorized] = useState(false);

  const requestSeqRef = useRef(0);

  const loadOrders = useCallback(async (targetOffset: number) => {
    const requestId = ++requestSeqRef.current;
    setIsLoading(true);
    setErrorMessage(null);
    setUnauthorized(false);

    try {
      const resp = await fetch(
        `/api/orders?limit=${DEFAULT_ORDERS_PAGE_SIZE}&offset=${targetOffset}`,
        { cache: "no-store" },
      );

      if (requestId !== requestSeqRef.current) {
        return;
      }

      if (resp.status === 401) {
        setUnauthorized(true);
        setOrderPage(null);
        void cartContext?.markSessionExpired();
        return;
      }

      if (!resp.ok) {
        setErrorMessage(await readOrderBffErrorMessage(resp, "Unable to load your orders right now."));
        return;
      }

      const payload = (await resp.json()) as OrderListResponse;
      if (requestId !== requestSeqRef.current) {
        return;
      }
      setOrderPage(payload);
    } catch {
      if (requestId === requestSeqRef.current) {
        setErrorMessage("Network error while loading your order history.");
      }
    } finally {
      if (requestId === requestSeqRef.current) {
        setIsLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    if (authStatus !== "authenticated") {
      requestSeqRef.current += 1;
      setIsLoading(false);
      if (authStatus === "guest") {
        setOrderPage(null);
        setErrorMessage(null);
      }
      return;
    }

    void loadOrders(offset);
    return () => {
      requestSeqRef.current += 1;
    };
  }, [authStatus, loadOrders, offset]);

  if (authStatus === "loading") {
    return (
      <div className="mx-auto max-w-5xl px-4 py-10 sm:px-6">
        <Card className="p-8 text-center">
          <p className="text-sm font-medium text-stone-600">Loading your orders...</p>
        </Card>
      </div>
    );
  }

  if (authStatus === "guest" || unauthorized) {
    return (
      <div className="mx-auto max-w-2xl px-4 py-12 sm:px-6">
        <Card className="space-y-4 p-6 sm:p-8">
          <Badge tone="neutral">Customer Account Required</Badge>
          <h1 className="text-2xl font-bold tracking-tight text-stone-900">
            Sign in to view your orders
          </h1>
          <p className="text-sm leading-6 text-stone-600">
            Track scheduled delivery windows, Click &amp; Collect pickup codes, payment verification,
            and order history from your customer account.
          </p>
          <div className="flex flex-wrap items-center gap-3 pt-1">
            <Link
              href="/account?next=/orders"
              className="inline-flex min-h-11 items-center justify-center rounded-lg bg-brand-600 px-5 py-2.5 text-sm font-semibold text-white shadow-sm hover:bg-brand-700"
            >
              Sign in to View Orders
            </Link>
            <Link
              href="/catalogue"
              className="inline-flex min-h-11 items-center justify-center rounded-lg border border-stone-300 bg-white px-5 py-2.5 text-sm font-semibold text-stone-800 hover:bg-stone-50"
            >
              Browse Catalogue
            </Link>
          </div>
        </Card>
      </div>
    );
  }

  const items = orderPage?.items ?? [];
  const total = orderPage?.total ?? 0;
  const pageLimit = orderPage?.limit ?? DEFAULT_ORDERS_PAGE_SIZE;
  const currentOffset = orderPage?.offset ?? offset;
  const rangeStart = total === 0 || items.length === 0 ? 0 : currentOffset + 1;
  const rangeEnd = currentOffset + items.length;
  const currentPage = Math.floor(currentOffset / Math.max(1, pageLimit)) + 1;
  const totalPages = Math.max(1, Math.ceil(total / Math.max(1, pageLimit)));
  const hasPrevious = currentOffset > 0;
  const hasNext = currentOffset + items.length < total;

  return (
    <div className="mx-auto max-w-5xl space-y-6 px-4 py-8 sm:px-6">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-stone-200 pb-5">
        <div>
          <p className="text-xs font-semibold uppercase tracking-[0.14em] text-brand-700">
            Order History
          </p>
          <h1 className="mt-1 text-2xl font-bold tracking-tight text-stone-900 sm:text-3xl">
            Your Orders
          </h1>
          {orderPage && total > 0 ? (
            <p className="mt-1 text-sm text-stone-600">
              Showing {rangeStart}–{rangeEnd} of {total} {total === 1 ? "order" : "orders"}
            </p>
          ) : null}
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <Button
            type="button"
            variant="secondary"
            disabled={isLoading}
            onClick={() => void loadOrders(offset)}
          >
            {isLoading ? "Refreshing..." : "Refresh"}
          </Button>
          <Link
            href="/catalogue"
            className="inline-flex min-h-10 items-center justify-center rounded-lg bg-brand-600 px-4 py-2 text-sm font-semibold text-white shadow-sm hover:bg-brand-700"
          >
            Shop Groceries
          </Link>
        </div>
      </div>

      {isLoading && !orderPage ? (
        <Card className="p-8 text-center">
          <p className="text-sm font-medium text-stone-600">Loading your orders...</p>
        </Card>
      ) : null}

      {errorMessage ? (
        <Card className="space-y-4 border-red-200 bg-red-50/70 p-6">
          <p role="alert" className="text-sm font-semibold text-red-900">
            {errorMessage}
          </p>
          <div>
            <Button type="button" variant="secondary" onClick={() => void loadOrders(offset)}>
              Retry
            </Button>
          </div>
        </Card>
      ) : null}

      {!isLoading && !errorMessage && orderPage && items.length === 0 ? (
        <Card className="space-y-4 p-8 text-center">
          <h2 className="text-xl font-bold text-stone-900">No orders placed yet</h2>
          <p className="mx-auto max-w-md text-sm text-stone-600">
            When you place an order for Home Delivery or Click &amp; Collect, it will appear here
            with live fulfilment updates and receipt details.
          </p>
          <div className="pt-2">
            <Link
              href="/catalogue"
              className="inline-flex min-h-11 items-center justify-center rounded-lg bg-brand-600 px-5 py-2.5 text-sm font-semibold text-white shadow-sm hover:bg-brand-700"
            >
              Browse Groceries
            </Link>
          </div>
        </Card>
      ) : null}

      {items.length > 0 ? (
        <ul className="space-y-4" aria-label="Customer orders">
          {items.map((order) => {
            const isPendingPayment = order.status === "PENDING_PAYMENT";
            return (
              <li key={order.id}>
                <Card className="p-5 sm:p-6">
                  <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
                    <div className="space-y-2">
                      <div className="flex flex-wrap items-center gap-2.5">
                        <h2 className="text-base font-bold text-stone-900 sm:text-lg">
                          <Link href={`/orders/${order.id}`} className="hover:text-brand-700">
                            {order.order_number}
                          </Link>
                        </h2>
                        <Badge tone={getOrderStatusTone(order.status)}>
                          {formatOrderStatusLabel(order.status)}
                        </Badge>
                        <Badge tone="neutral">{formatFulfilmentLabel(order.fulfilment_type)}</Badge>
                      </div>

                      <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-stone-600">
                        <span>Placed {formatOrderDateTime(order.created_at)}</span>
                        <span>
                          {order.item_count} {order.item_count === 1 ? "item" : "items"}
                        </span>
                        {order.slot ? (
                          <span>
                            Slot: {formatSlotDateHeading(order.slot.slot_date)} ·{" "}
                            {formatSlotTimeWindow(order.slot.starts_at, order.slot.ends_at)}
                          </span>
                        ) : null}
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center justify-between gap-4 border-t border-stone-100 pt-3 sm:flex-col sm:items-end sm:border-t-0 sm:pt-0">
                      <div className="sm:text-right">
                        <p className="text-lg font-extrabold text-stone-900">
                          {formatEur(order.total_amount)}
                        </p>
                        {hasPositiveDecimal(order.deposit_total) ? (
                          <p className="text-[11px] text-stone-500">
                            Incl. {formatEur(order.deposit_total)} DRS deposit
                          </p>
                        ) : null}
                      </div>

                      <Link
                        href={`/orders/${order.id}`}
                        className="inline-flex min-h-10 items-center justify-center rounded-lg border border-stone-300 bg-white px-4 py-2 text-sm font-semibold text-stone-800 hover:bg-stone-50"
                      >
                        {isPendingPayment ? "Complete Payment" : "View Order"}
                      </Link>
                    </div>
                  </div>
                </Card>
              </li>
            );
          })}
        </ul>
      ) : null}

      {orderPage && total > 0 ? (
        <nav
          aria-label="Orders pagination"
          className="flex flex-wrap items-center justify-between gap-3 border-t border-stone-200 pt-4"
        >
          <p className="text-xs font-medium text-stone-600">
            Page {currentPage} of {totalPages}
          </p>
          <div className="flex items-center gap-2">
            <Button
              type="button"
              variant="secondary"
              disabled={!hasPrevious || isLoading}
              onClick={() => setOffset(Math.max(0, currentOffset - pageLimit))}
            >
              Previous
            </Button>
            <Button
              type="button"
              variant="secondary"
              disabled={!hasNext || isLoading}
              onClick={() => setOffset(currentOffset + pageLimit)}
            >
              Next
            </Button>
          </div>
        </nav>
      ) : null}
    </div>
  );
}
