"use client";

import { useCallback, useEffect, useState } from "react";
import { formatEur } from "@/components/storefront/catalogue-helpers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type {
  LoyaltyAccountSummaryResponse,
  LoyaltyTransactionListResponse,
  LoyaltyTransactionType,
} from "@/lib/loyalty/types";

function formatTxnTypeLabel(type: LoyaltyTransactionType): {
  label: string;
  tone: "brand" | "amber" | "neutral";
} {
  switch (type) {
    case "EARN":
      return { label: "Earned", tone: "brand" };
    case "REDEEM":
      return { label: "Redeemed", tone: "amber" };
    case "REDEEM_RESTORE":
      return { label: "Restored", tone: "brand" };
    case "EARN_REVERSAL":
      return { label: "Refund Reversal", tone: "amber" };
    case "ADMIN_ADJUSTMENT":
      return { label: "Adjustment", tone: "neutral" };
  }
}

export function CustomerLoyaltyWallet() {
  const [account, setAccount] = useState<LoyaltyAccountSummaryResponse | null>(null);
  const [txns, setTxns] = useState<LoyaltyTransactionListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [offset, setOffset] = useState(0);
  const limit = 10;

  const loadWallet = useCallback(async (nextOffset: number) => {
    setLoading(true);
    setError(null);
    try {
      const [acctResp, txnsResp] = await Promise.all([
        fetch("/api/loyalty/account", { method: "GET", cache: "no-store" }),
        fetch(`/api/loyalty/transactions?limit=${limit}&offset=${nextOffset}`, {
          method: "GET",
          cache: "no-store",
        }),
      ]);
      if (acctResp.status === 404 || txnsResp.status === 404) {
        return;
      }
      if (!acctResp.ok) {
        setError("Unable to load your loyalty rewards balance right now.");
        return;
      }
      setAccount((await acctResp.json()) as LoyaltyAccountSummaryResponse);
      if (txnsResp.ok) {
        setTxns((await txnsResp.json()) as LoyaltyTransactionListResponse);
        setOffset(nextOffset);
      }
    } catch {
      // Best-effort wallet hydration
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadWallet(0);
  }, [loadWallet]);

  if (loading && !account) {
    return (
      <Card className="p-5 sm:p-6">
        <p className="text-xs text-stone-500">Loading loyalty rewards wallet...</p>
      </Card>
    );
  }

  if (error) {
    return (
      <Card className="p-5 sm:p-6">
        <p role="alert" className="text-xs font-medium text-red-700">
          {error}
        </p>
      </Card>
    );
  }

  if (!account) {
    return null;
  }

  const totalTxns = txns?.total ?? 0;

  return (
    <Card className="space-y-4 p-5 sm:p-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <Badge tone={account.config.is_enabled ? "brand" : "neutral"}>
            {account.config.is_enabled ? "Loyalty Rewards Active" : "Loyalty Paused"}
          </Badge>
          <h2 className="mt-2 text-lg font-bold text-stone-900">Loyalty & Rewards Wallet</h2>
          <p className="mt-0.5 text-xs text-stone-600">
            Earn {account.config.earn_points_per_eur} pt per €1 of net merchandise after discounts
            once orders are delivered or collected (DRS deposits &amp; delivery fees excluded).{" "}
            {account.config.redeem_points_per_eur} pts = €1.00 off (min{" "}
            {account.config.min_redeem_points} pts).
          </p>
        </div>

        <div className="rounded-xl border border-brand-600/20 bg-brand-50 px-4 py-2.5 text-right">
          <p className="text-[11px] font-semibold uppercase tracking-wide text-brand-900">
            Points Balance
          </p>
          <p className="text-2xl font-extrabold text-stone-900">{account.points_balance} pts</p>
          <p className="text-xs font-medium text-brand-800">
            Redeemable value: {formatEur(account.estimated_redeemable_eur)}
          </p>
        </div>
      </div>

      <dl className="grid gap-3 rounded-xl border border-stone-200 bg-stone-50/70 p-3.5 text-xs sm:grid-cols-3">
        <div>
          <dt className="text-stone-500">Available to Redeem</dt>
          <dd className="mt-0.5 font-bold text-stone-900">{account.redeemable_points} pts</dd>
        </div>
        <div>
          <dt className="text-stone-500">Lifetime Points Earned</dt>
          <dd className="mt-0.5 font-bold text-stone-900">{account.lifetime_points_earned} pts</dd>
        </div>
        <div>
          <dt className="text-stone-500">Lifetime Points Redeemed</dt>
          <dd className="mt-0.5 font-bold text-stone-900">
            {account.lifetime_points_redeemed} pts
          </dd>
        </div>
      </dl>

      <div className="space-y-2.5">
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-bold text-stone-900">Points Transaction History</h3>
          <span className="text-xs text-stone-500">{totalTxns} entries</span>
        </div>

        {!txns || txns.items.length === 0 ? (
          <p className="rounded-lg border border-stone-200 bg-stone-50 px-3.5 py-3 text-xs text-stone-600">
            No points activity yet. Points are credited when your order is delivered or collected.
          </p>
        ) : (
          <div className="overflow-x-auto rounded-xl border border-stone-200">
            <table className="min-w-full divide-y divide-stone-200 text-left text-xs">
              <thead className="bg-stone-50 text-[11px] font-semibold uppercase tracking-wide text-stone-600">
                <tr>
                  <th className="px-3 py-2">Type</th>
                  <th className="px-3 py-2">Details</th>
                  <th className="px-3 py-2 text-right">Points</th>
                  <th className="px-3 py-2 text-right">Balance</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-stone-100 bg-white">
                {txns.items.map((txn) => {
                  const meta = formatTxnTypeLabel(txn.transaction_type);
                  return (
                    <tr key={txn.id}>
                      <td className="whitespace-nowrap px-3 py-2.5">
                        <Badge tone={meta.tone}>{meta.label}</Badge>
                      </td>
                      <td className="px-3 py-2.5 text-stone-700">
                        <p className="font-medium text-stone-900">{txn.reason}</p>
                        <p className="text-[11px] text-stone-500">
                          {new Date(txn.created_at).toLocaleString("en-IE")}
                          {txn.qualifying_amount_eur != null
                            ? ` · Eligible: ${formatEur(txn.qualifying_amount_eur)}`
                            : ""}
                        </p>
                      </td>
                      <td
                        className={`whitespace-nowrap px-3 py-2.5 text-right font-bold ${
                          txn.points_delta > 0 ? "text-brand-700" : "text-amber-800"
                        }`}
                      >
                        {txn.points_delta > 0 ? `+${txn.points_delta}` : txn.points_delta}
                      </td>
                      <td className="whitespace-nowrap px-3 py-2.5 text-right font-semibold text-stone-900">
                        {txn.balance_after}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}

        {totalTxns > limit ? (
          <div className="flex items-center justify-end gap-2">
            <Button
              type="button"
              variant="secondary"
              disabled={loading || offset <= 0}
              onClick={() => void loadWallet(Math.max(0, offset - limit))}
              className="min-h-8 px-3 text-xs"
            >
              Previous
            </Button>
            <Button
              type="button"
              variant="secondary"
              disabled={loading || offset + limit >= totalTxns}
              onClick={() => void loadWallet(offset + limit)}
              className="min-h-8 px-3 text-xs"
            >
              Next
            </Button>
          </div>
        ) : null}
      </div>
    </Card>
  );
}
