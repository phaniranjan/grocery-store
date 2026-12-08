"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { formatEur } from "@/components/storefront/catalogue-helpers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type {
  AdminLoyaltyCustomerDetailResponse,
  AdminLoyaltyCustomerListResponse,
  LoyaltyConfigResponse,
} from "@/lib/loyalty/types";

async function readLoyaltyError(resp: Response, fallback: string): Promise<string> {
  try {
    const body = (await resp.json()) as { error?: { message?: string } };
    if (body.error?.message) {
      return body.error.message;
    }
  } catch {
    // keep fallback
  }
  return fallback;
}

function makeAdjustmentIdempotencyKey(): string {
  if (typeof globalThis.crypto !== "undefined" && typeof globalThis.crypto.randomUUID === "function") {
    return `loy_adj_${globalThis.crypto.randomUUID()}`;
  }
  return `loy_adj_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
}

export function AdminLoyaltyWorkspace() {
  const router = useRouter();
  const routerRef = useRef(router);
  routerRef.current = router;

  const [config, setConfig] = useState<LoyaltyConfigResponse | null>(null);
  const [isEnabled, setIsEnabled] = useState(true);
  const [earnRate, setEarnRate] = useState("1.00");
  const [redeemRate, setRedeemRate] = useState("100");
  const [minRedeem, setMinRedeem] = useState("100");
  const [maxRedeemPct, setMaxRedeemPct] = useState("50");

  const [customers, setCustomers] = useState<AdminLoyaltyCustomerListResponse | null>(null);
  const [searchInput, setSearchInput] = useState("");
  const [selectedCustomerId, setSelectedCustomerId] = useState<string | null>(null);
  const [detail, setDetail] = useState<AdminLoyaltyCustomerDetailResponse | null>(null);

  const [adjDelta, setAdjDelta] = useState("100");
  const [adjReason, setAdjReason] = useState("");

  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const redirectToLogin = useCallback(() => {
    routerRef.current.replace("/admin/login?next=/admin/loyalty");
  }, []);

  const loadCustomerDetail = useCallback(
    async (customerId: string) => {
      try {
        const resp = await fetch(
          `/api/admin/loyalty/customers/${customerId}?limit=20&offset=0`,
          { method: "GET", cache: "no-store" },
        );
        if (resp.status === 401) {
          redirectToLogin();
          return;
        }
        if (!resp.ok) {
          setErrorMessage(await readLoyaltyError(resp, "Unable to load customer ledger."));
          return;
        }
        setDetail((await resp.json()) as AdminLoyaltyCustomerDetailResponse);
      } catch {
        setErrorMessage("Network error while loading customer loyalty detail.");
      }
    },
    [redirectToLogin],
  );

  const loadInitialData = useCallback(
    async (query?: string, preserveCustomerId?: string) => {
      setLoading(true);
      setErrorMessage(null);
      try {
        const params = new URLSearchParams({ limit: "25", offset: "0" });
        if (query && query.trim()) {
          params.set("q", query.trim());
        }
        const [cfgResp, custResp] = await Promise.all([
          fetch("/api/admin/loyalty/config", { method: "GET", cache: "no-store" }),
          fetch(`/api/admin/loyalty/customers?${params.toString()}`, {
            method: "GET",
            cache: "no-store",
          }),
        ]);
        if (cfgResp.status === 401 || custResp.status === 401) {
          redirectToLogin();
          return;
        }
        if (!cfgResp.ok) {
          setErrorMessage(await readLoyaltyError(cfgResp, "Unable to load loyalty rules."));
          return;
        }
        const loadedCfg = (await cfgResp.json()) as LoyaltyConfigResponse;
        setConfig(loadedCfg);
        setIsEnabled(loadedCfg.is_enabled);
        setEarnRate(loadedCfg.earn_points_per_eur);
        setRedeemRate(String(loadedCfg.redeem_points_per_eur));
        setMinRedeem(String(loadedCfg.min_redeem_points));
        setMaxRedeemPct(String(loadedCfg.max_redeem_pct_of_merchandise));

        if (!custResp.ok) {
          setErrorMessage(await readLoyaltyError(custResp, "Unable to load customer wallets."));
          return;
        }
        const loadedCustomers = (await custResp.json()) as AdminLoyaltyCustomerListResponse;
        setCustomers(loadedCustomers);

        const nextTargetId =
          preserveCustomerId &&
          loadedCustomers.items.some((item) => item.customer_id === preserveCustomerId)
            ? preserveCustomerId
            : (loadedCustomers.items[0]?.customer_id ?? null);
        setSelectedCustomerId(nextTargetId);
        if (nextTargetId) {
          await loadCustomerDetail(nextTargetId);
        } else {
          setDetail(null);
        }
      } catch {
        setErrorMessage("Network error while loading loyalty administration.");
      } finally {
        setLoading(false);
      }
    },
    [loadCustomerDetail, redirectToLogin],
  );

  useEffect(() => {
    void loadInitialData();
  }, [loadInitialData]);

  async function handleSaveConfig(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setErrorMessage(null);
    setStatusMessage(null);
    setBusy(true);
    try {
      const resp = await fetch("/api/admin/loyalty/config", {
        method: "PATCH",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          is_enabled: isEnabled,
          earn_points_per_eur: earnRate.trim(),
          redeem_points_per_eur: Number.parseInt(redeemRate.trim(), 10),
          min_redeem_points: Number.parseInt(minRedeem.trim(), 10),
          max_redeem_pct_of_merchandise: Number.parseInt(maxRedeemPct.trim(), 10),
        }),
      });
      if (resp.status === 401) {
        redirectToLogin();
        return;
      }
      if (!resp.ok) {
        setErrorMessage(await readLoyaltyError(resp, "Unable to update loyalty rules."));
        return;
      }
      const updated = (await resp.json()) as LoyaltyConfigResponse;
      setConfig(updated);
      setStatusMessage("Updated loyalty rules successfully.");
    } catch {
      setErrorMessage("Network error while updating loyalty configuration.");
    } finally {
      setBusy(false);
    }
  }

  async function handleSearchSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    await loadInitialData(searchInput);
  }

  async function handleApplyAdjustment(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!detail) {
      return;
    }
    setErrorMessage(null);
    setStatusMessage(null);
    setBusy(true);
    try {
      const resp = await fetch(
        `/api/admin/loyalty/customers/${detail.customer.customer_id}/adjustments`,
        {
          method: "POST",
          credentials: "same-origin",
          headers: {
            "Content-Type": "application/json",
            "Idempotency-Key": makeAdjustmentIdempotencyKey(),
          },
          body: JSON.stringify({
            points_delta: Number.parseInt(adjDelta.trim(), 10),
            reason: adjReason.trim(),
          }),
        },
      );
      if (resp.status === 401) {
        redirectToLogin();
        return;
      }
      if (!resp.ok) {
        setErrorMessage(await readLoyaltyError(resp, "Unable to apply loyalty adjustment."));
        return;
      }
      setAdjReason("");
      setStatusMessage(
        `Applied adjustment to ${detail.customer.first_name} ${detail.customer.last_name}.`,
      );
      await loadInitialData(searchInput, detail.customer.customer_id);
    } catch {
      setErrorMessage("Network error while submitting loyalty adjustment.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-6">
      <div>
        <Badge tone="brand">Store Operations</Badge>
        <h1 className="mt-2 text-2xl font-bold text-stone-900">Customer Loyalty & Rewards</h1>
        <p className="mt-1 text-sm text-stone-600">
          Configure earn/redeem rates (on net discounted merchandise excluding DRS and delivery
          fees), inspect immutable customer point ledgers, and issue audited adjustments.
        </p>
      </div>

      {statusMessage ? (
        <p
          role="status"
          className="rounded-xl border border-brand-600/20 bg-brand-50 px-4 py-3 text-sm font-medium text-brand-900"
        >
          {statusMessage}
        </p>
      ) : null}

      {errorMessage ? (
        <p
          role="alert"
          className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm font-medium text-red-900"
        >
          {errorMessage}
        </p>
      ) : null}

      {/* Loyalty Program Rules Config */}
      <Card className="space-y-4 p-5 sm:p-6">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-lg font-bold text-stone-900">Program Earn &amp; Redeem Rules</h2>
            <p className="text-xs text-stone-600">
              Points are awarded only when orders transition to DELIVERED or COLLECTED.
            </p>
          </div>
          {config ? (
            <Badge tone={config.is_enabled ? "brand" : "neutral"}>
              {config.is_enabled ? "Active" : "Paused"}
            </Badge>
          ) : null}
        </div>

        <form onSubmit={handleSaveConfig} className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
          <div className="sm:col-span-2 lg:col-span-5">
            <label className="inline-flex items-center gap-2 text-sm font-medium text-stone-800">
              <input
                type="checkbox"
                checked={isEnabled}
                disabled={busy || loading}
                onChange={(e) => setIsEnabled(e.target.checked)}
                className="h-4 w-4 rounded border-stone-300 text-brand-600"
              />
              Enable customer loyalty earning and redemption
            </label>
          </div>

          <div>
            <label
              htmlFor="loyalty-earn-rate"
              className="block text-xs font-semibold text-stone-700"
            >
              Earn rate (pts / EUR)
            </label>
            <input
              id="loyalty-earn-rate"
              type="text"
              required
              value={earnRate}
              disabled={busy || loading}
              onChange={(e) => setEarnRate(e.target.value)}
              className="mt-1 h-10 w-full rounded-lg border border-stone-300 px-3 text-sm"
            />
          </div>

          <div>
            <label
              htmlFor="loyalty-redeem-rate"
              className="block text-xs font-semibold text-stone-700"
            >
              Redeem rate (pts = EUR 1)
            </label>
            <input
              id="loyalty-redeem-rate"
              type="number"
              min={1}
              required
              value={redeemRate}
              disabled={busy || loading}
              onChange={(e) => setRedeemRate(e.target.value)}
              className="mt-1 h-10 w-full rounded-lg border border-stone-300 px-3 text-sm"
            />
          </div>

          <div>
            <label
              htmlFor="loyalty-min-redeem"
              className="block text-xs font-semibold text-stone-700"
            >
              Min redeem points
            </label>
            <input
              id="loyalty-min-redeem"
              type="number"
              min={0}
              required
              value={minRedeem}
              disabled={busy || loading}
              onChange={(e) => setMinRedeem(e.target.value)}
              className="mt-1 h-10 w-full rounded-lg border border-stone-300 px-3 text-sm"
            />
          </div>

          <div>
            <label
              htmlFor="loyalty-max-pct"
              className="block text-xs font-semibold text-stone-700"
            >
              Max merchandise % off
            </label>
            <input
              id="loyalty-max-pct"
              type="number"
              min={1}
              max={100}
              required
              value={maxRedeemPct}
              disabled={busy || loading}
              onChange={(e) => setMaxRedeemPct(e.target.value)}
              className="mt-1 h-10 w-full rounded-lg border border-stone-300 px-3 text-sm"
            />
          </div>

          <div className="flex items-end">
            <Button type="submit" variant="primary" disabled={busy || loading} className="w-full min-h-10">
              Save Loyalty Rules
            </Button>
          </div>
        </form>
      </Card>

      {/* Customer Wallets & Detail */}
      <div className="grid gap-6 lg:grid-cols-[minmax(0,360px)_1fr]">
        <Card className="space-y-4 p-5">
          <form onSubmit={handleSearchSubmit} className="flex gap-2">
            <input
              type="search"
              aria-label="Search customer wallets"
              placeholder="Name or email..."
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              className="h-10 min-w-0 flex-1 rounded-lg border border-stone-300 px-3 text-sm"
            />
            <Button type="submit" variant="secondary" disabled={loading || busy} className="min-h-10 px-3">
              Search
            </Button>
          </form>

          {loading && !customers ? (
            <p className="text-xs text-stone-500">Loading customers...</p>
          ) : !customers || customers.items.length === 0 ? (
            <p className="text-xs text-stone-600">No customers matched your filter.</p>
          ) : (
            <ul className="divide-y divide-stone-100">
              {customers.items.map((cust) => {
                const selected = cust.customer_id === selectedCustomerId;
                return (
                  <li key={cust.customer_id}>
                    <button
                      type="button"
                      onClick={() => {
                        setSelectedCustomerId(cust.customer_id);
                        void loadCustomerDetail(cust.customer_id);
                      }}
                      className={`w-full rounded-lg px-3 py-2.5 text-left transition ${
                        selected ? "bg-brand-50 ring-1 ring-brand-600/30" : "hover:bg-stone-50"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-sm font-bold text-stone-900">
                          {cust.first_name} {cust.last_name}
                        </span>
                        <Badge tone="brand">{cust.points_balance} pts</Badge>
                      </div>
                      <p className="mt-0.5 truncate text-xs text-stone-500">{cust.email}</p>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </Card>

        <Card className="space-y-5 p-5 sm:p-6">
          {!detail ? (
            <p className="text-sm text-stone-600">Select a customer to view wallet history and apply adjustments.</p>
          ) : (
            <>
              <div className="flex flex-wrap items-start justify-between gap-3 border-b border-stone-200 pb-4">
                <div>
                  <h2 className="text-lg font-bold text-stone-900">
                    {detail.customer.first_name} {detail.customer.last_name}
                  </h2>
                  <p className="text-xs text-stone-500">{detail.customer.email}</p>
                </div>
                <div className="text-right">
                  <p className="text-xl font-extrabold text-stone-900">
                    {detail.customer.points_balance} pts
                  </p>
                  <p className="text-xs text-stone-500">
                    Earned {detail.customer.lifetime_points_earned} · Redeemed{" "}
                    {detail.customer.lifetime_points_redeemed}
                  </p>
                </div>
              </div>

              <form onSubmit={handleApplyAdjustment} className="grid gap-3 rounded-xl border border-stone-200 bg-stone-50/70 p-4 sm:grid-cols-[160px_1fr_auto]">
                <div>
                  <label
                    htmlFor="adj-points-delta"
                    className="block text-xs font-semibold text-stone-700"
                  >
                    Points (+/-)
                  </label>
                  <input
                    id="adj-points-delta"
                    type="number"
                    required
                    value={adjDelta}
                    disabled={busy}
                    onChange={(e) => setAdjDelta(e.target.value)}
                    className="mt-1 h-10 w-full rounded-lg border border-stone-300 bg-white px-3 text-sm"
                  />
                </div>
                <div>
                  <label
                    htmlFor="adj-reason"
                    className="block text-xs font-semibold text-stone-700"
                  >
                    Audit Reason
                  </label>
                  <input
                    id="adj-reason"
                    type="text"
                    required
                    minLength={3}
                    maxLength={300}
                    placeholder="Service goodwill or balance correction..."
                    value={adjReason}
                    disabled={busy}
                    onChange={(e) => setAdjReason(e.target.value)}
                    className="mt-1 h-10 w-full rounded-lg border border-stone-300 bg-white px-3 text-sm"
                  />
                </div>
                <div className="flex items-end">
                  <Button type="submit" variant="primary" disabled={busy || !adjReason.trim()} className="min-h-10">
                    Apply Adjustment
                  </Button>
                </div>
              </form>

              <div>
                <h3 className="mb-2 text-sm font-bold text-stone-900">
                  Immutable Ledger ({detail.total_transactions})
                </h3>
                {detail.transactions.length === 0 ? (
                  <p className="text-xs text-stone-500">No ledger entries yet for this customer.</p>
                ) : (
                  <div className="overflow-x-auto rounded-xl border border-stone-200">
                    <table className="min-w-full divide-y divide-stone-200 text-left text-xs">
                      <thead className="bg-stone-50 text-[11px] font-semibold uppercase text-stone-600">
                        <tr>
                          <th className="px-3 py-2">Type</th>
                          <th className="px-3 py-2">Reason</th>
                          <th className="px-3 py-2 text-right">Delta</th>
                          <th className="px-3 py-2 text-right">Balance</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-stone-100 bg-white">
                        {detail.transactions.map((txn) => (
                          <tr key={txn.id}>
                            <td className="whitespace-nowrap px-3 py-2">
                              <Badge tone={txn.points_delta > 0 ? "brand" : "amber"}>
                                {txn.transaction_type}
                              </Badge>
                            </td>
                            <td className="px-3 py-2 text-stone-700">
                              <p className="font-medium text-stone-900">{txn.reason}</p>
                              <p className="text-[11px] text-stone-500">
                                {new Date(txn.created_at).toLocaleString("en-IE")}
                                {txn.qualifying_amount_eur != null
                                  ? ` · Base: ${formatEur(txn.qualifying_amount_eur)}`
                                  : ""}
                              </p>
                            </td>
                            <td className="whitespace-nowrap px-3 py-2 text-right font-bold">
                              {txn.points_delta > 0 ? `+${txn.points_delta}` : txn.points_delta}
                            </td>
                            <td className="whitespace-nowrap px-3 py-2 text-right font-semibold">
                              {txn.balance_after}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </>
          )}
        </Card>
      </div>
    </div>
  );
}
