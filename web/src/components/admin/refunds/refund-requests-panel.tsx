"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { formatDateTimeDublin, formatEur } from "@/components/admin/ops/ops-helpers";
import {
  formatReasonCodeLabel,
  formatRefundRequestStatusLabel,
  formatRefundStatusLabel,
  formatReturnStatusLabel,
  parseRefundsBffError,
  refundRequestStatusTone,
  refundStatusTone,
} from "@/components/admin/refunds/refunds-helpers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import type {
  RefundRequestListResponse,
  RefundRequestResponse,
  RefundRequestStatus,
} from "@/lib/returns-refunds/types";

export interface RefundRequestsPanelProps {
  onSessionExpired: () => void;
  onDataChanged: () => void;
}

const STATUS_FILTER_OPTIONS: Array<{ value: "" | RefundRequestStatus; label: string }> = [
  { value: "", label: "All statuses" },
  { value: "REQUESTED", label: "Requested" },
  { value: "UNDER_REVIEW", label: "Under Review" },
  { value: "APPROVED", label: "Approved (Pending Settlement)" },
  { value: "REFUNDED", label: "Refunded" },
  { value: "REJECTED", label: "Rejected" },
  { value: "CANCELLED", label: "Cancelled" },
];

export function RefundRequestsPanel({
  onSessionExpired,
  onDataChanged,
}: RefundRequestsPanelProps) {
  const [requests, setRequests] = useState<RefundRequestResponse[]>([]);
  const [total, setTotal] = useState(0);
  const [statusFilter, setStatusFilter] = useState<"" | RefundRequestStatus>("");
  const [searchQuery, setSearchQuery] = useState("");
  const [appliedQuery, setAppliedQuery] = useState("");
  const [isLoading, setIsLoading] = useState(true);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [selected, setSelected] = useState<RefundRequestResponse | null>(null);

  const [approvedAmountInput, setApprovedAmountInput] = useState("");
  const [resolutionNoteInput, setResolutionNoteInput] = useState("");
  const [requiresReturnInput, setRequiresReturnInput] = useState(false);
  const [actionBusy, setActionBusy] = useState(false);
  const [actionStatus, setActionStatus] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [approvalIdemKey, setApprovalIdemKey] = useState<string | null>(null);

  const loadList = useCallback(async () => {
    setIsLoading(true);
    setErrorMessage(null);
    try {
      const qs = new URLSearchParams({ limit: "50", offset: "0" });
      if (statusFilter) {
        qs.set("status", statusFilter);
      }
      if (appliedQuery) {
        qs.set("q", appliedQuery);
      }
      const resp = await fetch(`/api/admin/refund-requests?${qs.toString()}`, {
        method: "GET",
        credentials: "same-origin",
      });
      if (resp.status === 401) {
        onSessionExpired();
        return;
      }
      if (!resp.ok) {
        setErrorMessage(await parseRefundsBffError(resp, "Unable to load refund requests."));
        return;
      }
      const data = (await resp.json()) as RefundRequestListResponse;
      setRequests(data.items);
      setTotal(data.total);
      setSelected((prev) => {
        const nextMatch =
          (prev && data.items.find((item) => item.id === prev.id)) ?? data.items[0] ?? null;
        if (nextMatch) {
          setSelectedId(nextMatch.id);
          setApprovedAmountInput(nextMatch.approved_amount ?? nextMatch.requested_amount);
          setRequiresReturnInput(nextMatch.requires_return);
        } else {
          setSelectedId(null);
        }
        return nextMatch;
      });
    } catch {
      setErrorMessage("Network error while loading refund requests.");
    } finally {
      setIsLoading(false);
    }
  }, [appliedQuery, onSessionExpired, statusFilter]);

  useEffect(() => {
    void loadList();
  }, [loadList]);

  function selectRequest(item: RefundRequestResponse) {
    setSelectedId(item.id);
    setSelected(item);
    setApprovedAmountInput(item.approved_amount ?? item.requested_amount);
    setResolutionNoteInput(item.resolution_note ?? "");
    setRequiresReturnInput(item.requires_return);
    setApprovalIdemKey(null);
    setActionStatus(null);
    setErrorMessage(null);
  }

  function handleSearchSubmit(e: FormEvent) {
    e.preventDefault();
    setAppliedQuery(searchQuery.trim());
  }

  async function runAction(
    url: string,
    body: unknown,
    successText: string,
    idempotencyKey?: string,
  ) {
    setActionBusy(true);
    setErrorMessage(null);
    setActionStatus(null);
    try {
      const resp = await fetch(url, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          ...(idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {}),
        },
        body: JSON.stringify(body),
      });
      if (resp.status === 401) {
        onSessionExpired();
        return;
      }
      if (!resp.ok) {
        setErrorMessage(await parseRefundsBffError(resp, "Refund request action failed."));
        await loadList();
        return;
      }
      const updated = (await resp.json()) as RefundRequestResponse;
      setSelected(updated);
      setSelectedId(updated.id);
      setApprovalIdemKey(null);
      setActionStatus(successText);
      await loadList();
      onDataChanged();
    } catch {
      setErrorMessage("Network error while updating refund request.");
    } finally {
      setActionBusy(false);
    }
  }

  const canReviewOrReject =
    selected?.status === "REQUESTED" || selected?.status === "UNDER_REVIEW";
  const canRetryPayout = selected?.status === "APPROVED";

  return (
    <div className="space-y-4">
      <Card className="p-4 sm:p-5">
        <form onSubmit={handleSearchSubmit} className="flex flex-wrap items-end gap-3">
          <div className="min-w-[200px] flex-1">
            <Input
              id="refund-req-search"
              label="Search requests"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Request #, order #, or reason"
            />
          </div>
          <div>
            <label
              htmlFor="refund-req-status"
              className="mb-1.5 block text-xs font-semibold uppercase tracking-wide text-stone-600"
            >
              Status
            </label>
            <select
              id="refund-req-status"
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value as "" | RefundRequestStatus)}
              className="h-10 rounded-xl border border-stone-300 bg-white px-3 text-sm text-stone-900"
            >
              {STATUS_FILTER_OPTIONS.map((opt) => (
                <option key={opt.label} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>
          <Button type="submit" variant="secondary">
            Filter
          </Button>
        </form>
      </Card>

      {errorMessage ? (
        <p
          role="alert"
          className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm font-medium text-red-900"
        >
          {errorMessage}
        </p>
      ) : null}

      {actionStatus ? (
        <p
          role="status"
          className="rounded-xl border border-brand-600/25 bg-brand-100 px-4 py-3 text-sm font-medium text-brand-900"
        >
          {actionStatus}
        </p>
      ) : null}

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.25fr)]">
        <Card className="p-4 sm:p-5">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-base font-bold text-stone-900">
              Refund Requests ({total})
            </h2>
          </div>

          {isLoading ? (
            <p className="py-8 text-sm text-stone-500">Loading refund requests...</p>
          ) : requests.length === 0 ? (
            <p className="py-8 text-sm text-stone-500">No refund requests match this filter.</p>
          ) : (
            <ul className="space-y-2.5">
              {requests.map((item) => {
                const active = item.id === selectedId;
                return (
                  <li key={item.id}>
                    <button
                      type="button"
                      onClick={() => selectRequest(item)}
                      className={`w-full rounded-xl border p-3.5 text-left transition-colors ${
                        active
                          ? "border-brand-600 bg-brand-50/60"
                          : "border-stone-200 bg-white hover:border-stone-300"
                      }`}
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-mono text-xs font-bold text-stone-900">
                          {item.request_number}
                        </span>
                        <Badge tone={refundRequestStatusTone(item.status)}>
                          {formatRefundRequestStatusLabel(item.status)}
                        </Badge>
                      </div>
                      <div className="mt-1.5 flex items-center justify-between text-xs text-stone-600">
                        <span>{item.order_number ?? item.order_id}</span>
                        <span className="font-semibold text-stone-900">
                          {formatEur(item.approved_amount ?? item.requested_amount)}
                        </span>
                      </div>
                      <p className="mt-1 truncate text-xs text-stone-500">
                        {formatReasonCodeLabel(item.reason_code)} · {item.reason}
                      </p>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </Card>

        <Card className="space-y-4 p-5 sm:p-6">
          {selected ? (
            <>
              <div className="flex flex-wrap items-start justify-between gap-3 border-b border-stone-200 pb-4">
                <div>
                  <p className="font-mono text-xs font-semibold text-stone-500">
                    {selected.request_number}
                  </p>
                  <h3 className="mt-0.5 text-lg font-bold text-stone-900">
                    Order{" "}
                    <Link
                      href={`/admin/orders?order=${selected.order_id}`}
                      className="text-brand-700 underline underline-offset-2"
                    >
                      {selected.order_number ?? selected.order_id}
                    </Link>
                  </h3>
                  <p className="mt-1 text-xs text-stone-500">
                    Submitted {formatDateTimeDublin(selected.created_at)}
                  </p>
                </div>
                <Badge tone={refundRequestStatusTone(selected.status)}>
                  {formatRefundRequestStatusLabel(selected.status)}
                </Badge>
              </div>

              <dl className="grid grid-cols-2 gap-3 text-sm">
                <div>
                  <dt className="text-xs text-stone-500">Reason</dt>
                  <dd className="font-semibold text-stone-900">
                    {formatReasonCodeLabel(selected.reason_code)}
                  </dd>
                </div>
                <div>
                  <dt className="text-xs text-stone-500">Physical Return Required</dt>
                  <dd className="font-semibold text-stone-900">
                    {selected.requires_return ? "Yes (must be RECEIVED/INSPECTED)" : "No"}
                  </dd>
                </div>
                <div>
                  <dt className="text-xs text-stone-500">Requested Amount</dt>
                  <dd className="font-semibold text-stone-900">
                    {formatEur(selected.requested_amount)}
                  </dd>
                </div>
                <div>
                  <dt className="text-xs text-stone-500">Approved Amount</dt>
                  <dd className="font-semibold text-stone-900">
                    {selected.approved_amount ? formatEur(selected.approved_amount) : "Pending"}
                  </dd>
                </div>
              </dl>

              <p className="rounded-xl bg-stone-50 px-3.5 py-2.5 text-xs text-stone-700">
                {selected.reason}
              </p>

              {(selected.items ?? []).length > 0 ? (
                <div className="space-y-1.5">
                  <h4 className="text-xs font-semibold uppercase tracking-wide text-stone-600">
                    Claimed Order Items
                  </h4>
                  <ul className="space-y-1.5">
                    {(selected.items ?? []).map((line) => (
                      <li
                        key={line.id}
                        className="flex items-center justify-between rounded-lg border border-stone-200 px-3 py-2 text-xs"
                      >
                        <span className="text-stone-700">
                          Item {line.order_item_id.slice(0, 8)} · Qty {line.requested_qty}
                          {line.reason ? ` · ${line.reason}` : ""}
                        </span>
                        <span className="font-semibold text-stone-900">
                          {formatEur(line.requested_amount)}
                        </span>
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}

              {(selected.linked_returns ?? []).length > 0 ? (
                <div className="space-y-1.5">
                  <h4 className="text-xs font-semibold uppercase tracking-wide text-stone-600">
                    Linked Physical Returns
                  </h4>
                  <ul className="space-y-1.5">
                    {(selected.linked_returns ?? []).map((ret) => (
                      <li
                        key={ret.id}
                        className="flex items-center justify-between rounded-lg border border-stone-200 px-3 py-2 text-xs"
                      >
                        <span className="font-mono font-semibold text-stone-800">
                          {ret.return_number}
                        </span>
                        <Badge tone="neutral">{formatReturnStatusLabel(ret.status)}</Badge>
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}

              {selected.refund ? (
                <div className="rounded-xl border border-stone-200 bg-stone-50 p-3.5 text-xs">
                  <div className="flex items-center justify-between">
                    <span className="font-semibold text-stone-800">
                      Stripe Refund Ledger ({selected.refund.stripe_refund_id ?? "Pending ID"})
                    </span>
                    <Badge tone={refundStatusTone(selected.refund.status)}>
                      {formatRefundStatusLabel(selected.refund.status)}
                    </Badge>
                  </div>
                  <p className="mt-1 text-stone-600">
                    Amount: {formatEur(selected.refund.amount)} · {selected.refund.reason}
                  </p>
                </div>
              ) : null}

              {canReviewOrReject ? (
                <div className="space-y-3 border-t border-stone-200 pt-4">
                  <div className="grid gap-3 sm:grid-cols-2">
                    <Input
                      id="approve-amount-input"
                      label="Approved amount (EUR)"
                      value={approvedAmountInput}
                      onChange={(e) => setApprovedAmountInput(e.target.value)}
                      disabled={actionBusy}
                    />
                    <Input
                      id="resolution-note-input"
                      label="Manager note"
                      value={resolutionNoteInput}
                      onChange={(e) => setResolutionNoteInput(e.target.value)}
                      placeholder="Review or decision note"
                      disabled={actionBusy}
                    />
                  </div>
                  <label className="flex items-center gap-2 text-xs font-medium text-stone-700">
                    <input
                      type="checkbox"
                      checked={requiresReturnInput}
                      onChange={(e) => setRequiresReturnInput(e.target.checked)}
                      disabled={actionBusy}
                    />
                    Require physical return receipt before approval
                  </label>
                  <div className="flex flex-wrap gap-2">
                    {selected.status === "REQUESTED" ? (
                      <Button
                        type="button"
                        variant="secondary"
                        disabled={actionBusy}
                        onClick={() =>
                          void runAction(
                            `/api/admin/refund-requests/${selected.id}/review`,
                            {
                              requires_return: requiresReturnInput,
                              ...(resolutionNoteInput.trim()
                                ? { resolution_note: resolutionNoteInput.trim() }
                                : {}),
                            },
                            `Moved ${selected.request_number} to Under Review.`,
                          )
                        }
                      >
                        Move to Review
                      </Button>
                    ) : null}
                    <Button
                      type="button"
                      variant="primary"
                      disabled={actionBusy}
                      onClick={() => {
                        const key = approvalIdemKey ?? `approve-${selected.id}-${Date.now()}`;
                        setApprovalIdemKey(key);
                        void runAction(
                          `/api/admin/refund-requests/${selected.id}/approve`,
                          {
                            ...(approvedAmountInput.trim()
                              ? { approved_amount: approvedAmountInput.trim() }
                              : {}),
                            ...(resolutionNoteInput.trim()
                              ? { resolution_note: resolutionNoteInput.trim() }
                              : {}),
                          },
                          `Approved and refunded ${selected.request_number}.`,
                          key,
                        );
                      }}
                    >
                      Approve &amp; Issue Refund
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      disabled={actionBusy}
                      onClick={() =>
                        void runAction(
                          `/api/admin/refund-requests/${selected.id}/reject`,
                          {
                            ...(resolutionNoteInput.trim()
                              ? { resolution_note: resolutionNoteInput.trim() }
                              : {}),
                          },
                          `Rejected ${selected.request_number}.`,
                        )
                      }
                    >
                      Reject Request
                    </Button>
                  </div>
                </div>
              ) : null}

              {canRetryPayout ? (
                <div className="space-y-2 border-t border-stone-200 pt-4">
                  <p className="text-xs text-stone-600">
                    This request is approved with an unsettled Stripe payout. Retry idempotently to
                    reconcile or re-submit without duplicating refunds.
                  </p>
                  <Button
                    type="button"
                    variant="primary"
                    disabled={actionBusy}
                    onClick={() =>
                      void runAction(
                        `/api/admin/refund-requests/${selected.id}/retry-refund`,
                        {},
                        `Reconciled payout for ${selected.request_number}.`,
                        `retry-${selected.id}-${Date.now()}`,
                      )
                    }
                  >
                    Retry Stripe Payout
                  </Button>
                </div>
              ) : null}
            </>
          ) : (
            <p className="py-8 text-sm text-stone-500">
              Select a refund request to review details, verify linked returns, or execute payout.
            </p>
          )}
        </Card>
      </div>
    </div>
  );
}
