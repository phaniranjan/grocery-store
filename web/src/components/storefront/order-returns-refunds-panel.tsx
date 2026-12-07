"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  formatReasonCodeLabel,
  formatRefundRequestStatusLabel,
  formatReturnMethodLabel,
  formatReturnStatusLabel,
  parseRefundsBffError,
  refundRequestStatusTone,
  returnStatusTone,
} from "@/components/admin/refunds/refunds-helpers";
import { formatEur } from "@/components/storefront/catalogue-helpers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { formatOrderDateTime } from "@/lib/orders/helpers";
import type { OrderDetailResponse } from "@/lib/orders/types";
import type {
  RefundReasonCode,
  RefundRequestListResponse,
  RefundRequestResponse,
  ReturnListResponse,
  ReturnMethod,
  ReturnResponse,
} from "@/lib/returns-refunds/types";

export interface OrderReturnsRefundsPanelProps {
  order: OrderDetailResponse;
}

const REASON_OPTIONS: Array<{ value: RefundReasonCode; label: string }> = [
  { value: "MISSING_ITEM", label: "Missing Item" },
  { value: "DAMAGED_OR_SPOILED", label: "Damaged or Spoiled" },
  { value: "WRONG_ITEM", label: "Wrong Item" },
  { value: "QUALITY_ISSUE", label: "Quality Issue" },
  { value: "LATE_DELIVERY", label: "Late Delivery" },
  { value: "CHANGED_MIND", label: "Changed Mind" },
  { value: "OTHER", label: "Other" },
];

function computeFulfilledQty(item: OrderDetailResponse["items"][number]): number {
  if (item.pick_status === "OUT_OF_STOCK") {
    return 0;
  }
  return Number(item.picked_qty ?? item.ordered_qty);
}

export function OrderReturnsRefundsPanel({ order }: OrderReturnsRefundsPanelProps) {
  const [refundRequests, setRefundRequests] = useState<RefundRequestResponse[]>([]);
  const [returnsList, setReturnsList] = useState<ReturnResponse[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);

  const [showRefundForm, setShowRefundForm] = useState(false);
  const [reasonCode, setReasonCode] = useState<RefundReasonCode>("DAMAGED_OR_SPOILED");
  const [refundReason, setRefundReason] = useState("");
  const [requestedAmount, setRequestedAmount] = useState("");
  const [requiresReturn, setRequiresReturn] = useState(false);

  const [showReturnForm, setShowReturnForm] = useState(false);
  const [returnMethod, setReturnMethod] = useState<ReturnMethod>("IN_STORE_DROP_OFF");
  const [returnReason, setReturnReason] = useState("");
  const [selectedReturnItemId, setSelectedReturnItemId] = useState("");
  const [returnQty, setReturnQty] = useState("1");
  const [linkedRefundReqId, setLinkedRefundReqId] = useState("");

  const [submitting, setSubmitting] = useState(false);

  const eligibleItems = order.items.filter((item) => computeFulfilledQty(item) > 0);

  useEffect(() => {
    const firstEligible = eligibleItems[0];
    if (!selectedReturnItemId && firstEligible) {
      setSelectedReturnItemId(firstEligible.id);
    }
  }, [eligibleItems, selectedReturnItemId]);

  const loadData = useCallback(async () => {
    setIsLoading(true);
    setErrorMessage(null);
    try {
      const [rrResp, retResp] = await Promise.all([
        fetch(`/api/orders/${order.id}/refund-requests`, { cache: "no-store" }),
        fetch(`/api/orders/${order.id}/returns`, { cache: "no-store" }),
      ]);
      if (rrResp.ok) {
        const rrData = (await rrResp.json()) as RefundRequestListResponse;
        setRefundRequests(rrData.items);
      }
      if (retResp.ok) {
        const retData = (await retResp.json()) as ReturnListResponse;
        setReturnsList(retData.items);
      }
      if (!rrResp.ok && !retResp.ok) {
        setErrorMessage("Unable to load refund and return history for this order.");
      }
    } catch {
      setErrorMessage("Network error while loading refunds and returns.");
    } finally {
      setIsLoading(false);
    }
  }, [order.id]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  async function handleSubmitRefundRequest(e: FormEvent) {
    e.preventDefault();
    setErrorMessage(null);
    setStatusMessage(null);
    if (!refundReason.trim() || !requestedAmount.trim()) {
      setErrorMessage("Please enter a reason and requested refund amount in EUR.");
      return;
    }
    setSubmitting(true);
    try {
      const resp = await fetch(`/api/orders/${order.id}/refund-requests`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          reason_code: reasonCode,
          reason: refundReason.trim(),
          requested_amount: requestedAmount.trim(),
          requires_return: requiresReturn,
        }),
      });
      if (!resp.ok) {
        setErrorMessage(await parseRefundsBffError(resp, "Unable to submit refund request."));
        return;
      }
      const created = (await resp.json()) as RefundRequestResponse;
      setShowRefundForm(false);
      setRefundReason("");
      setRequestedAmount("");
      setRequiresReturn(false);
      setStatusMessage(`Refund request ${created.request_number} submitted.`);
      await loadData();
    } catch {
      setErrorMessage("Network error while submitting refund request.");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleSubmitReturn(e: FormEvent) {
    e.preventDefault();
    setErrorMessage(null);
    setStatusMessage(null);
    if (!selectedReturnItemId || !returnReason.trim() || !returnQty.trim()) {
      setErrorMessage("Please choose an item, return quantity, and reason.");
      return;
    }
    setSubmitting(true);
    try {
      const resp = await fetch(`/api/orders/${order.id}/returns`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          return_method: returnMethod,
          reason: returnReason.trim(),
          ...(linkedRefundReqId ? { refund_request_id: linkedRefundReqId } : {}),
          items: [
            {
              order_item_id: selectedReturnItemId,
              requested_qty: returnQty.trim(),
            },
          ],
        }),
      });
      if (!resp.ok) {
        setErrorMessage(await parseRefundsBffError(resp, "Unable to submit return request."));
        return;
      }
      const created = (await resp.json()) as ReturnResponse;
      setShowReturnForm(false);
      setReturnReason("");
      setReturnQty("1");
      setLinkedRefundReqId("");
      setStatusMessage(`Return request ${created.return_number} submitted.`);
      await loadData();
    } catch {
      setErrorMessage("Network error while submitting return request.");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleCancelRefundRequest(requestId: string) {
    setErrorMessage(null);
    setStatusMessage(null);
    setSubmitting(true);
    try {
      const resp = await fetch(`/api/refund-requests/${requestId}/cancel`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      if (!resp.ok) {
        setErrorMessage(await parseRefundsBffError(resp, "Unable to cancel refund request."));
        return;
      }
      setStatusMessage("Refund request cancelled.");
      await loadData();
    } catch {
      setErrorMessage("Network error while cancelling refund request.");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleCancelReturn(returnId: string) {
    setErrorMessage(null);
    setStatusMessage(null);
    setSubmitting(true);
    try {
      const resp = await fetch(`/api/returns/${returnId}/cancel`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      if (!resp.ok) {
        setErrorMessage(await parseRefundsBffError(resp, "Unable to cancel return request."));
        return;
      }
      setStatusMessage("Return request cancelled.");
      await loadData();
    } catch {
      setErrorMessage("Network error while cancelling return request.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Card className="space-y-4 p-5 sm:p-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-lg font-bold text-stone-900">Refunds &amp; Physical Returns</h2>
          <p className="text-xs text-stone-600">
            Request a refund for damaged or missing groceries, or arrange a physical return.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button
            type="button"
            variant="secondary"
            onClick={() => {
              setShowRefundForm((prev) => !prev);
              setShowReturnForm(false);
            }}
          >
            {showRefundForm ? "Close Refund Form" : "Request Refund"}
          </Button>
          {eligibleItems.length > 0 ? (
            <Button
              type="button"
              variant="secondary"
              onClick={() => {
                setShowReturnForm((prev) => !prev);
                setShowRefundForm(false);
              }}
            >
              {showReturnForm ? "Close Return Form" : "Request Return"}
            </Button>
          ) : null}
        </div>
      </div>

      {errorMessage ? (
        <p
          role="alert"
          className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs font-medium text-red-900"
        >
          {errorMessage}
        </p>
      ) : null}

      {statusMessage ? (
        <p
          role="status"
          className="rounded-lg border border-brand-600/25 bg-brand-100 px-3 py-2 text-xs font-medium text-brand-900"
        >
          {statusMessage}
        </p>
      ) : null}

      {showRefundForm ? (
        <form
          onSubmit={(e) => void handleSubmitRefundRequest(e)}
          className="space-y-3 rounded-xl border border-stone-200 bg-stone-50 p-4"
        >
          <h3 className="text-sm font-bold text-stone-900">Submit Refund Request</h3>
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label
                htmlFor="customer-refund-reason-code"
                className="mb-1.5 block text-xs font-semibold uppercase tracking-wide text-stone-600"
              >
                Issue type
              </label>
              <select
                id="customer-refund-reason-code"
                value={reasonCode}
                onChange={(e) => setReasonCode(e.target.value as RefundReasonCode)}
                className="h-10 w-full rounded-xl border border-stone-300 bg-white px-3 text-sm text-stone-900"
                disabled={submitting}
              >
                {REASON_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>
            <Input
              id="customer-refund-amount"
              label="Requested refund (EUR)"
              value={requestedAmount}
              onChange={(e) => setRequestedAmount(e.target.value)}
              placeholder="e.g. 5.00"
              disabled={submitting}
            />
          </div>
          <Input
            id="customer-refund-reason"
            label="Details"
            value={refundReason}
            onChange={(e) => setRefundReason(e.target.value)}
            placeholder="Describe which item was missing, damaged, or unsatisfactory"
            disabled={submitting}
          />
          <label className="flex items-center gap-2 text-xs text-stone-700">
            <input
              type="checkbox"
              checked={requiresReturn}
              onChange={(e) => setRequiresReturn(e.target.checked)}
              disabled={submitting}
            />
            I plan to return physical items for this refund
          </label>
          <Button type="submit" variant="primary" disabled={submitting}>
            {submitting ? "Submitting..." : "Submit Refund Request"}
          </Button>
        </form>
      ) : null}

      {showReturnForm ? (
        <form
          onSubmit={(e) => void handleSubmitReturn(e)}
          className="space-y-3 rounded-xl border border-stone-200 bg-stone-50 p-4"
        >
          <h3 className="text-sm font-bold text-stone-900">Request Physical Return</h3>
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label
                htmlFor="customer-return-method"
                className="mb-1.5 block text-xs font-semibold uppercase tracking-wide text-stone-600"
              >
                Return method
              </label>
              <select
                id="customer-return-method"
                value={returnMethod}
                onChange={(e) => setReturnMethod(e.target.value as ReturnMethod)}
                className="h-10 w-full rounded-xl border border-stone-300 bg-white px-3 text-sm text-stone-900"
                disabled={submitting}
              >
                <option value="IN_STORE_DROP_OFF">In-Store Drop-Off</option>
                <option value="DRIVER_PICKUP">Driver Pickup</option>
              </select>
            </div>
            <div>
              <label
                htmlFor="customer-return-item"
                className="mb-1.5 block text-xs font-semibold uppercase tracking-wide text-stone-600"
              >
                Item to return
              </label>
              <select
                id="customer-return-item"
                value={selectedReturnItemId}
                onChange={(e) => setSelectedReturnItemId(e.target.value)}
                className="h-10 w-full rounded-xl border border-stone-300 bg-white px-3 text-sm text-stone-900"
                disabled={submitting}
              >
                {eligibleItems.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.product_name_snapshot} (max {computeFulfilledQty(item)})
                  </option>
                ))}
              </select>
            </div>
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <Input
              id="customer-return-qty"
              label="Quantity to return"
              value={returnQty}
              onChange={(e) => setReturnQty(e.target.value)}
              disabled={submitting}
            />
            {refundRequests.length > 0 ? (
              <div>
                <label
                  htmlFor="customer-return-linked-rr"
                  className="mb-1.5 block text-xs font-semibold uppercase tracking-wide text-stone-600"
                >
                  Link to refund request (optional)
                </label>
                <select
                  id="customer-return-linked-rr"
                  value={linkedRefundReqId}
                  onChange={(e) => setLinkedRefundReqId(e.target.value)}
                  className="h-10 w-full rounded-xl border border-stone-300 bg-white px-3 text-sm text-stone-900"
                  disabled={submitting}
                >
                  <option value="">Standalone physical return</option>
                  {refundRequests
                    .filter((rr) => rr.status !== "CANCELLED" && rr.status !== "REJECTED")
                    .map((rr) => (
                      <option key={rr.id} value={rr.id}>
                        {rr.request_number} ({formatEur(rr.requested_amount)})
                      </option>
                    ))}
                </select>
              </div>
            ) : null}
          </div>
          <Input
            id="customer-return-reason"
            label="Return reason"
            value={returnReason}
            onChange={(e) => setReturnReason(e.target.value)}
            placeholder="Reason for physical return"
            disabled={submitting}
          />
          <Button type="submit" variant="primary" disabled={submitting}>
            {submitting ? "Submitting..." : "Submit Return Request"}
          </Button>
        </form>
      ) : null}

      {isLoading ? (
        <p className="text-xs text-stone-500">Loading refund and return history...</p>
      ) : (
        <div className="space-y-4">
          {refundRequests.length > 0 ? (
            <div className="space-y-2">
              <h3 className="text-xs font-semibold uppercase tracking-wide text-stone-500">
                Your Refund Requests
              </h3>
              <ul className="space-y-2">
                {refundRequests.map((rr) => (
                  <li
                    key={rr.id}
                    className="rounded-xl border border-stone-200 bg-white p-3 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-mono font-bold text-stone-900">
                        {rr.request_number}
                      </span>
                      <Badge tone={refundRequestStatusTone(rr.status)}>
                        {formatRefundRequestStatusLabel(rr.status)}
                      </Badge>
                    </div>
                    <p className="mt-1 text-stone-700">
                      {formatReasonCodeLabel(rr.reason_code)} ·{" "}
                      {formatEur(rr.approved_amount ?? rr.requested_amount)} · {rr.reason}
                    </p>
                    <div className="mt-1.5 flex items-center justify-between text-[11px] text-stone-500">
                      <span>{formatOrderDateTime(rr.created_at)}</span>
                      {rr.status === "REQUESTED" ? (
                        <Button
                          type="button"
                          variant="ghost"
                          disabled={submitting}
                          onClick={() => void handleCancelRefundRequest(rr.id)}
                        >
                          Cancel Request
                        </Button>
                      ) : null}
                    </div>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          {returnsList.length > 0 ? (
            <div className="space-y-2">
              <h3 className="text-xs font-semibold uppercase tracking-wide text-stone-500">
                Your Physical Returns
              </h3>
              <ul className="space-y-2">
                {returnsList.map((ret) => (
                  <li
                    key={ret.id}
                    className="rounded-xl border border-stone-200 bg-white p-3 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-mono font-bold text-stone-900">
                        {ret.return_number}
                      </span>
                      <Badge tone={returnStatusTone(ret.status)}>
                        {formatReturnStatusLabel(ret.status)}
                      </Badge>
                    </div>
                    <p className="mt-1 text-stone-700">
                      {formatReturnMethodLabel(ret.return_method)} · {ret.reason}
                    </p>
                    <ul className="mt-1.5 space-y-1 text-[11px] text-stone-600">
                      {ret.items.map((item) => (
                        <li key={item.id}>
                          {item.product_name_snapshot}: requested {item.requested_qty}
                          {Number(item.received_qty) > 0
                            ? ` · received ${item.received_qty}`
                            : ""}
                        </li>
                      ))}
                    </ul>
                    <div className="mt-1.5 flex items-center justify-between text-[11px] text-stone-500">
                      <span>{formatOrderDateTime(ret.created_at)}</span>
                      {ret.status === "REQUESTED" || ret.status === "AUTHORIZED" ? (
                        <Button
                          type="button"
                          variant="ghost"
                          disabled={submitting}
                          onClick={() => void handleCancelReturn(ret.id)}
                        >
                          Cancel Return
                        </Button>
                      ) : null}
                    </div>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      )}
    </Card>
  );
}
