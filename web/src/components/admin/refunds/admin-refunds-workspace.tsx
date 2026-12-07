"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { AdminPortalHeader } from "@/components/admin/admin-session-gate";
import { formatDateTimeDublin, formatEur, formatPaymentStatusLabel } from "@/components/admin/ops/ops-helpers";
import { RefundRequestsPanel } from "@/components/admin/refunds/refund-requests-panel";
import { ReturnsPanel } from "@/components/admin/refunds/returns-panel";
import {
  formatRefundStatusLabel,
  parseRefundsBffError,
  refundStatusTone,
} from "@/components/admin/refunds/refunds-helpers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import type { AuthenticatedUser } from "@/lib/auth/roles";
import type {
  AdminManualRefundResponse,
  AdminRefundLedgerItemResponse,
  AdminRefundLedgerListResponse,
} from "@/lib/returns-refunds/types";

type RefundsTab = "refund-requests" | "returns" | "ledger";

export interface AdminRefundsWorkspaceProps {
  user: AuthenticatedUser;
}

export function AdminRefundsWorkspace({ user }: AdminRefundsWorkspaceProps) {
  const router = useRouter();
  const routerRef = useRef(router);
  routerRef.current = router;

  const [activeTab, setActiveTab] = useState<RefundsTab>("refund-requests");
  const [ledgerItems, setLedgerItems] = useState<AdminRefundLedgerItemResponse[]>([]);
  const [ledgerTotal, setLedgerTotal] = useState(0);
  const [ledgerLoading, setLedgerLoading] = useState(false);
  const [ledgerError, setLedgerError] = useState<string | null>(null);

  const [manualOrderId, setManualOrderId] = useState("");
  const [manualAmount, setManualAmount] = useState("");
  const [manualReason, setManualReason] = useState("");
  const [manualBusy, setManualBusy] = useState(false);
  const [manualStatus, setManualStatus] = useState<string | null>(null);
  const [manualError, setManualError] = useState<string | null>(null);

  const handleSessionExpired = useCallback(() => {
    routerRef.current.replace("/admin/login?reason=session_expired");
  }, []);

  const loadLedger = useCallback(async () => {
    setLedgerLoading(true);
    setLedgerError(null);
    try {
      const resp = await fetch("/api/admin/refunds?limit=50&offset=0", {
        method: "GET",
        credentials: "same-origin",
      });
      if (resp.status === 401) {
        handleSessionExpired();
        return;
      }
      if (!resp.ok) {
        setLedgerError(await parseRefundsBffError(resp, "Unable to load Stripe refund ledger."));
        return;
      }
      const data = (await resp.json()) as AdminRefundLedgerListResponse;
      setLedgerItems(data.items);
      setLedgerTotal(data.total);
    } catch {
      setLedgerError("Network error while loading refund ledger.");
    } finally {
      setLedgerLoading(false);
    }
  }, [handleSessionExpired]);

  useEffect(() => {
    if (activeTab === "ledger") {
      void loadLedger();
    }
  }, [activeTab, loadLedger]);

  async function handleManualRefundSubmit(e: FormEvent) {
    e.preventDefault();
    setManualError(null);
    setManualStatus(null);
    const trimmedOrderId = manualOrderId.trim();
    if (!trimmedOrderId || !manualReason.trim()) {
      setManualError("Order ID and refund reason are required.");
      return;
    }
    setManualBusy(true);
    try {
      const resp = await fetch(`/api/admin/orders/${trimmedOrderId}/refunds`, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "Idempotency-Key": `manual-${trimmedOrderId}-${Date.now()}`,
        },
        body: JSON.stringify({
          ...(manualAmount.trim() ? { amount: manualAmount.trim() } : {}),
          reason: manualReason.trim(),
        }),
      });
      if (resp.status === 401) {
        handleSessionExpired();
        return;
      }
      if (!resp.ok) {
        setManualError(await parseRefundsBffError(resp, "Unable to issue manual refund."));
        return;
      }
      const res = (await resp.json()) as AdminManualRefundResponse;
      setManualStatus(
        `Issued ${formatEur(res.amount)} refund (${res.stripe_refund_id ?? res.status}).`,
      );
      setManualAmount("");
      setManualReason("");
      await loadLedger();
    } catch {
      setManualError("Network error while issuing manual refund.");
    } finally {
      setManualBusy(false);
    }
  }

  return (
    <div className="space-y-6">
      <Card className="p-6 sm:p-8">
        <AdminPortalHeader
          user={user}
          showLogout={false}
          title="Refunds & Returns"
          subtitle="Review customer refund claims, process recoverable Stripe payouts, authorize physical returns, and record post-inspection inventory restocking."
        />

        <div className="mt-5 flex flex-wrap gap-2" role="tablist" aria-label="Refunds and returns">
          {(
            [
              ["refund-requests", "Refund Requests"],
              ["returns", "Physical Returns"],
              ["ledger", "Refund Ledger & Manual Refunds"],
            ] as const
          ).map(([tabKey, label]) => {
            const selected = activeTab === tabKey;
            return (
              <button
                key={tabKey}
                type="button"
                role="tab"
                aria-selected={selected}
                onClick={() => setActiveTab(tabKey)}
                className={`rounded-full px-4 py-2 text-sm font-semibold transition-colors ${
                  selected
                    ? "bg-brand-600 text-white"
                    : "bg-stone-100 text-stone-700 hover:bg-stone-200"
                }`}
              >
                {label}
              </button>
            );
          })}
        </div>
      </Card>

      {activeTab === "refund-requests" ? (
        <RefundRequestsPanel
          onSessionExpired={handleSessionExpired}
          onDataChanged={() => {}}
        />
      ) : null}

      {activeTab === "returns" ? (
        <ReturnsPanel
          onSessionExpired={handleSessionExpired}
          onDataChanged={() => {}}
        />
      ) : null}

      {activeTab === "ledger" ? (
        <div className="space-y-6">
          <Card className="p-5 sm:p-6">
            <h2 className="text-base font-bold text-stone-900">Issue Direct Manual Refund</h2>
            <p className="mt-1 text-xs text-stone-600">
              Executes an idempotent full or partial Stripe refund without creating a physical
              return. Leave amount blank to refund the full remaining captured balance.
            </p>
            <form
              onSubmit={(e) => void handleManualRefundSubmit(e)}
              className="mt-4 grid gap-3 sm:grid-cols-3"
            >
              <Input
                id="manual-refund-order-id"
                label="Order UUID"
                value={manualOrderId}
                onChange={(e) => setManualOrderId(e.target.value)}
                placeholder="Order UUID"
                disabled={manualBusy}
              />
              <Input
                id="manual-refund-amount"
                label="Amount EUR (optional)"
                value={manualAmount}
                onChange={(e) => setManualAmount(e.target.value)}
                placeholder="e.g. 5.00"
                disabled={manualBusy}
              />
              <Input
                id="manual-refund-reason"
                label="Reason"
                value={manualReason}
                onChange={(e) => setManualReason(e.target.value)}
                placeholder="Store credit or adjustment reason"
                disabled={manualBusy}
              />
              <div className="sm:col-span-3">
                <Button type="submit" variant="primary" disabled={manualBusy}>
                  {manualBusy ? "Processing..." : "Issue Manual Refund"}
                </Button>
              </div>
            </form>
            {manualError ? (
              <p
                role="alert"
                className="mt-3 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs font-medium text-red-900"
              >
                {manualError}
              </p>
            ) : null}
            {manualStatus ? (
              <p
                role="status"
                className="mt-3 rounded-lg border border-brand-600/25 bg-brand-100 px-3 py-2 text-xs font-medium text-brand-900"
              >
                {manualStatus}
              </p>
            ) : null}
          </Card>

          <Card className="p-5 sm:p-6">
            <h2 className="mb-3 text-base font-bold text-stone-900">
              Stripe Refund Ledger ({ledgerTotal})
            </h2>
            {ledgerError ? (
              <p
                role="alert"
                className="mb-3 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs font-medium text-red-900"
              >
                {ledgerError}
              </p>
            ) : null}
            {ledgerLoading ? (
              <p className="py-6 text-sm text-stone-500">Loading refund ledger...</p>
            ) : ledgerItems.length === 0 ? (
              <p className="py-6 text-sm text-stone-500">No Stripe refunds recorded yet.</p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead>
                    <tr className="border-b border-stone-200 text-stone-500">
                      <th className="py-2 pr-3">Order</th>
                      <th className="py-2 pr-3">Amount</th>
                      <th className="py-2 pr-3">Status</th>
                      <th className="py-2 pr-3">Payment</th>
                      <th className="py-2 pr-3">Stripe Refund ID</th>
                      <th className="py-2 pr-3">Reason</th>
                      <th className="py-2">Created</th>
                    </tr>
                  </thead>
                  <tbody>
                    {ledgerItems.map((entry) => (
                      <tr key={entry.id} className="border-b border-stone-100">
                        <td className="py-2.5 pr-3 font-semibold text-stone-900">
                          {entry.order_number}
                        </td>
                        <td className="py-2.5 pr-3 font-semibold text-stone-900">
                          {formatEur(entry.amount)}
                        </td>
                        <td className="py-2.5 pr-3">
                          <Badge tone={refundStatusTone(entry.status)}>
                            {formatRefundStatusLabel(entry.status)}
                          </Badge>
                        </td>
                        <td className="py-2.5 pr-3 text-stone-600">
                          {formatPaymentStatusLabel(entry.payment_status)}
                        </td>
                        <td className="py-2.5 pr-3 font-mono text-[11px] text-stone-600">
                          {entry.stripe_refund_id ?? "Pending"}
                        </td>
                        <td className="py-2.5 pr-3 text-stone-700">{entry.reason}</td>
                        <td className="py-2.5 text-stone-500">
                          {formatDateTimeDublin(entry.created_at)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
        </div>
      ) : null}
    </div>
  );
}
