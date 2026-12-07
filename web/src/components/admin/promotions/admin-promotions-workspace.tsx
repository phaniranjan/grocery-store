"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { formatDateTimeDublin, formatEur } from "@/components/admin/ops/ops-helpers";
import {
  formatDiscountSummary,
  formatLifecycleStatusLabel,
  lifecycleStatusTone,
  parsePromotionsBffError,
  toDatetimeLocalInputValue,
  toUtcIsoFromInput,
} from "@/components/admin/promotions/promotions-helpers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { formatRoleLabel, type AuthenticatedUser } from "@/lib/auth/roles";
import type {
  AdminPromotionDetailResponse,
  AdminPromotionListResponse,
  AdminPromotionRedemptionListResponse,
  DiscountType,
  PromotionLifecycleStatus,
  PromotionResponse,
} from "@/lib/promotions/types";

export interface AdminPromotionsWorkspaceProps {
  user: AuthenticatedUser;
}

const LIFECYCLE_FILTER_OPTIONS: Array<{
  value: "" | PromotionLifecycleStatus;
  label: string;
}> = [
  { value: "", label: "All statuses" },
  { value: "LIVE", label: "Live" },
  { value: "SCHEDULED", label: "Scheduled" },
  { value: "EXPIRED", label: "Expired" },
  { value: "EXHAUSTED", label: "Limit Reached" },
  { value: "INACTIVE", label: "Inactive" },
];

function defaultCreateWindow(): { startsAt: string; endsAt: string } {
  const now = new Date();
  const nextWeek = new Date(now.getTime() + 7 * 24 * 60 * 60 * 1000);
  return {
    startsAt: toDatetimeLocalInputValue(now.toISOString()),
    endsAt: toDatetimeLocalInputValue(nextWeek.toISOString()),
  };
}

export function AdminPromotionsWorkspace({ user }: AdminPromotionsWorkspaceProps) {
  const router = useRouter();
  const [promotions, setPromotions] = useState<PromotionResponse[]>([]);
  const [totalPromotions, setTotalPromotions] = useState(0);
  const [isLoading, setIsLoading] = useState(true);
  const [listError, setListError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);

  const [searchInput, setSearchInput] = useState("");
  const [appliedCodeQuery, setAppliedCodeQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<"" | PromotionLifecycleStatus>("");

  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [selectedDetail, setSelectedDetail] = useState<AdminPromotionDetailResponse | null>(null);
  const [redemptions, setRedemptions] = useState<AdminPromotionRedemptionListResponse | null>(null);
  const [redemptionsOffset, setRedemptionsOffset] = useState(0);
  const [isLoadingDetail, setIsLoadingDetail] = useState(false);
  const [busy, setBusy] = useState(false);

  // Create promotion form
  const initialWindow = useMemo(() => defaultCreateWindow(), []);
  const [showCreateForm, setShowCreateForm] = useState(false);
  const [createCode, setCreateCode] = useState("");
  const [createType, setCreateType] = useState<DiscountType>("PERCENTAGE");
  const [createValue, setCreateValue] = useState("10.00");
  const [createMinOrder, setCreateMinOrder] = useState("20.00");
  const [createMaxDiscount, setCreateMaxDiscount] = useState("");
  const [createMaxTotalUses, setCreateMaxTotalUses] = useState("");
  const [createMaxPerCust, setCreateMaxPerCust] = useState("1");
  const [createStartsAt, setCreateStartsAt] = useState(initialWindow.startsAt);
  const [createEndsAt, setCreateEndsAt] = useState(initialWindow.endsAt);
  const [createActive, setCreateActive] = useState(true);

  // Edit selected promotion form
  const [editType, setEditType] = useState<DiscountType>("PERCENTAGE");
  const [editValue, setEditValue] = useState("");
  const [editMinOrder, setEditMinOrder] = useState("");
  const [editMaxDiscount, setEditMaxDiscount] = useState("");
  const [editMaxTotalUses, setEditMaxTotalUses] = useState("");
  const [editMaxPerCust, setEditMaxPerCust] = useState("");
  const [editStartsAt, setEditStartsAt] = useState("");
  const [editEndsAt, setEditEndsAt] = useState("");

  const redirectToLogin = useCallback(() => {
    router.replace("/admin/login?reason=session_expired&next=%2Fadmin%2Fpromotions");
  }, [router]);

  const hydrateEditForm = useCallback((promo: PromotionResponse) => {
    setEditType(promo.discount_type);
    setEditValue(promo.discount_value);
    setEditMinOrder(promo.min_order_eur);
    setEditMaxDiscount(promo.max_discount_eur ?? "");
    setEditMaxTotalUses(promo.max_total_uses !== null && promo.max_total_uses !== undefined ? String(promo.max_total_uses) : "");
    setEditMaxPerCust(String(promo.max_uses_per_customer));
    setEditStartsAt(toDatetimeLocalInputValue(promo.starts_at));
    setEditEndsAt(toDatetimeLocalInputValue(promo.ends_at));
  }, []);

  const loadSelectedPromoDetails = useCallback(
    async (promotionId: string, offset = 0) => {
      setIsLoadingDetail(true);
      try {
        const [detailResp, ledgerResp] = await Promise.all([
          fetch(`/api/admin/promotions/${promotionId}`, { credentials: "same-origin" }),
          fetch(
            `/api/admin/promotions/${promotionId}/redemptions?limit=10&offset=${offset}`,
            { credentials: "same-origin" },
          ),
        ]);
        if (detailResp.status === 401 || ledgerResp.status === 401) {
          redirectToLogin();
          return;
        }
        if (!detailResp.ok) {
          setActionError(
            await parsePromotionsBffError(detailResp, "Unable to load promotion detail."),
          );
          return;
        }
        const detailData = (await detailResp.json()) as AdminPromotionDetailResponse;
        setSelectedDetail(detailData);
        hydrateEditForm(detailData.promotion);

        if (ledgerResp.ok) {
          const ledgerData = (await ledgerResp.json()) as AdminPromotionRedemptionListResponse;
          setRedemptions(ledgerData);
          setRedemptionsOffset(offset);
        }
      } catch {
        setActionError("Network error while loading promotion details.");
      } finally {
        setIsLoadingDetail(false);
      }
    },
    [hydrateEditForm, redirectToLogin],
  );

  const loadPromotions = useCallback(
    async (preferredId?: string | null) => {
      setIsLoading(true);
      setListError(null);
      try {
        const params = new URLSearchParams({ limit: "50", offset: "0" });
        if (appliedCodeQuery.trim()) {
          params.set("code", appliedCodeQuery.trim());
        }
        if (statusFilter) {
          params.set("status", statusFilter);
        }
        const resp = await fetch(`/api/admin/promotions?${params.toString()}`, {
          credentials: "same-origin",
        });
        if (resp.status === 401) {
          redirectToLogin();
          return;
        }
        if (!resp.ok) {
          setListError(await parsePromotionsBffError(resp, "Unable to load promotions."));
          return;
        }
        const data = (await resp.json()) as AdminPromotionListResponse;
        setPromotions(data.items);
        setTotalPromotions(data.total);

        const targetId =
          preferredId !== undefined
            ? preferredId
            : selectedId && data.items.some((p) => p.id === selectedId)
              ? selectedId
              : (data.items[0]?.id ?? null);

        setSelectedId(targetId);
        if (targetId) {
          await loadSelectedPromoDetails(targetId, 0);
        } else {
          setSelectedDetail(null);
          setRedemptions(null);
        }
      } catch {
        setListError("Network error while loading promotions.");
      } finally {
        setIsLoading(false);
      }
    },
    [appliedCodeQuery, statusFilter, selectedId, loadSelectedPromoDetails, redirectToLogin],
  );

  useEffect(() => {
    void loadPromotions();
  }, [loadPromotions]);

  function handleFilterSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setAppliedCodeQuery(searchInput.trim());
  }

  async function handleSelectPromotion(promo: PromotionResponse) {
    setActionError(null);
    setStatusMessage(null);
    setSelectedId(promo.id);
    await loadSelectedPromoDetails(promo.id, 0);
  }

  async function handleCreatePromotion(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setActionError(null);
    setStatusMessage(null);

    const startsIso = toUtcIsoFromInput(createStartsAt);
    const endsIso = toUtcIsoFromInput(createEndsAt);
    if (!startsIso || !endsIso) {
      setActionError("Provide valid start and end timestamps.");
      return;
    }

    setBusy(true);
    try {
      const payload = {
        code: createCode.trim().toUpperCase(),
        discount_type: createType,
        discount_value: createValue.trim(),
        min_order_eur: createMinOrder.trim() || "0.00",
        max_discount_eur: createMaxDiscount.trim() ? createMaxDiscount.trim() : null,
        max_total_uses: createMaxTotalUses.trim()
          ? Number.parseInt(createMaxTotalUses.trim(), 10)
          : null,
        max_uses_per_customer: Number.parseInt(createMaxPerCust.trim() || "1", 10),
        starts_at: startsIso,
        ends_at: endsIso,
        is_active: createActive,
      };
      const resp = await fetch("/api/admin/promotions", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (resp.status === 401) {
        redirectToLogin();
        return;
      }
      if (!resp.ok) {
        setActionError(await parsePromotionsBffError(resp, "Unable to create promotion."));
        return;
      }
      const created = (await resp.json()) as PromotionResponse;
      setShowCreateForm(false);
      setCreateCode("");
      setStatusMessage(`Created promotion ${created.code}.`);
      await loadPromotions(created.id);
    } catch {
      setActionError("Network error while creating promotion.");
    } finally {
      setBusy(false);
    }
  }

  async function handleUpdatePromotion(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selectedDetail) {
      return;
    }
    setActionError(null);
    setStatusMessage(null);

    const startsIso = toUtcIsoFromInput(editStartsAt);
    const endsIso = toUtcIsoFromInput(editEndsAt);
    if (!startsIso || !endsIso) {
      setActionError("Provide valid start and end timestamps.");
      return;
    }

    setBusy(true);
    try {
      const payload = {
        discount_type: editType,
        discount_value: editValue.trim(),
        min_order_eur: editMinOrder.trim() || "0.00",
        max_discount_eur: editMaxDiscount.trim() ? editMaxDiscount.trim() : null,
        max_total_uses: editMaxTotalUses.trim()
          ? Number.parseInt(editMaxTotalUses.trim(), 10)
          : null,
        max_uses_per_customer: Number.parseInt(editMaxPerCust.trim() || "1", 10),
        starts_at: startsIso,
        ends_at: endsIso,
      };
      const resp = await fetch(`/api/admin/promotions/${selectedDetail.promotion.id}`, {
        method: "PATCH",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (resp.status === 401) {
        redirectToLogin();
        return;
      }
      if (!resp.ok) {
        setActionError(await parsePromotionsBffError(resp, "Unable to update promotion."));
        return;
      }
      const updated = (await resp.json()) as PromotionResponse;
      setStatusMessage(`Saved updates to ${updated.code}.`);
      await loadPromotions(updated.id);
    } catch {
      setActionError("Network error while updating promotion.");
    } finally {
      setBusy(false);
    }
  }

  async function handleToggleActive(promo: PromotionResponse) {
    setActionError(null);
    setStatusMessage(null);
    setBusy(true);
    try {
      const nextActive = !promo.is_active;
      const resp = await fetch(`/api/admin/promotions/${promo.id}`, {
        method: "PATCH",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ is_active: nextActive }),
      });
      if (resp.status === 401) {
        redirectToLogin();
        return;
      }
      if (!resp.ok) {
        setActionError(await parsePromotionsBffError(resp, "Unable to update promotion status."));
        return;
      }
      setStatusMessage(
        nextActive ? `Activated ${promo.code}.` : `Paused ${promo.code}.`,
      );
      await loadPromotions(promo.id);
    } catch {
      setActionError("Network error while updating promotion status.");
    } finally {
      setBusy(false);
    }
  }

  const liveCount = promotions.filter((p) => p.lifecycle_status === "LIVE").length;
  const scheduledCount = promotions.filter((p) => p.lifecycle_status === "SCHEDULED").length;

  return (
    <div className="space-y-6">
      <Card className="p-6 sm:p-8">
        <div className="flex flex-wrap items-start justify-between gap-4 border-b border-stone-200 pb-6">
          <div>
            <div className="flex flex-wrap items-center gap-2.5">
              <Badge tone="brand">{formatRoleLabel(user.role)}</Badge>
              <span className="text-sm font-medium text-stone-700">{user.email}</span>
            </div>
            <h1 className="mt-3 text-2xl font-bold tracking-tight text-stone-900">
              Promotions &amp; Vouchers
            </h1>
            <p className="mt-1 text-sm text-stone-600">
              Configure percentage and fixed-amount promo codes, redemption caps, active windows,
              and track order redemptions.
            </p>
          </div>
          <Button
            type="button"
            variant={showCreateForm ? "secondary" : "primary"}
            onClick={() => {
              setShowCreateForm((prev) => !prev);
              setActionError(null);
            }}
          >
            {showCreateForm ? "Close Create Form" : "Create Promotion"}
          </Button>
        </div>

        <dl className="mt-5 grid gap-3 sm:grid-cols-3">
          <div className="rounded-xl bg-stone-50 px-4 py-3">
            <dt className="text-xs font-semibold uppercase tracking-wide text-stone-500">
              Total Matching
            </dt>
            <dd className="mt-1 text-xl font-bold text-stone-900">{totalPromotions}</dd>
          </div>
          <div className="rounded-xl bg-stone-50 px-4 py-3">
            <dt className="text-xs font-semibold uppercase tracking-wide text-stone-500">
              Live Now
            </dt>
            <dd className="mt-1 text-xl font-bold text-brand-700">{liveCount}</dd>
          </div>
          <div className="rounded-xl bg-stone-50 px-4 py-3">
            <dt className="text-xs font-semibold uppercase tracking-wide text-stone-500">
              Scheduled
            </dt>
            <dd className="mt-1 text-xl font-bold text-stone-900">{scheduledCount}</dd>
          </div>
        </dl>
      </Card>

      {showCreateForm ? (
        <Card className="p-5 sm:p-6">
          <h2 className="text-lg font-bold text-stone-900">New Promotion Campaign</h2>
          <p className="mt-1 text-xs text-stone-600">
            Discounts apply strictly to merchandise subtotals (excluding DRS deposits and delivery
            fees).
          </p>
          <form onSubmit={handleCreatePromotion} className="mt-4 space-y-4">
            <div className="grid gap-4 sm:grid-cols-3">
              <Input
                id="create-promo-code"
                label="Promo code"
                value={createCode}
                onChange={(e) => setCreateCode(e.target.value)}
                placeholder="e.g. AUTUMN15"
                required
                disabled={busy}
              />
              <div>
                <label
                  htmlFor="create-promo-type"
                  className="mb-1.5 block text-sm font-medium text-stone-900"
                >
                  Discount type
                </label>
                <select
                  id="create-promo-type"
                  value={createType}
                  onChange={(e) => setCreateType(e.target.value as DiscountType)}
                  disabled={busy}
                  className="h-11 w-full rounded-lg border border-stone-300 bg-white px-3 text-sm text-stone-900"
                >
                  <option value="PERCENTAGE">Percentage (%)</option>
                  <option value="FIXED_AMOUNT">Fixed Amount (€)</option>
                </select>
              </div>
              <Input
                id="create-promo-value"
                label={createType === "PERCENTAGE" ? "Discount (%)" : "Discount (EUR)"}
                value={createValue}
                onChange={(e) => setCreateValue(e.target.value)}
                required
                disabled={busy}
              />
            </div>

            <div className="grid gap-4 sm:grid-cols-4">
              <Input
                id="create-promo-min-order"
                label="Min order (EUR)"
                value={createMinOrder}
                onChange={(e) => setCreateMinOrder(e.target.value)}
                required
                disabled={busy}
              />
              <Input
                id="create-promo-max-discount"
                label="Max discount cap (EUR)"
                value={createMaxDiscount}
                onChange={(e) => setCreateMaxDiscount(e.target.value)}
                placeholder="Optional"
                disabled={busy}
              />
              <Input
                id="create-promo-max-total"
                label="Max total uses"
                type="number"
                min={1}
                value={createMaxTotalUses}
                onChange={(e) => setCreateMaxTotalUses(e.target.value)}
                placeholder="Unlimited"
                disabled={busy}
              />
              <Input
                id="create-promo-max-cust"
                label="Max uses per customer"
                type="number"
                min={1}
                value={createMaxPerCust}
                onChange={(e) => setCreateMaxPerCust(e.target.value)}
                required
                disabled={busy}
              />
            </div>

            <div className="grid gap-4 sm:grid-cols-2">
              <Input
                id="create-promo-starts"
                label="Starts at"
                type="datetime-local"
                value={createStartsAt}
                onChange={(e) => setCreateStartsAt(e.target.value)}
                required
                disabled={busy}
              />
              <Input
                id="create-promo-ends"
                label="Ends at"
                type="datetime-local"
                value={createEndsAt}
                onChange={(e) => setCreateEndsAt(e.target.value)}
                required
                disabled={busy}
              />
            </div>

            <label className="flex items-center gap-2 text-sm font-medium text-stone-700">
              <input
                type="checkbox"
                checked={createActive}
                onChange={(e) => setCreateActive(e.target.checked)}
                disabled={busy}
                className="h-4 w-4 rounded border-stone-300 text-brand-600 focus:ring-brand-600"
              />
              Activate immediately within schedule window
            </label>

            <div className="flex flex-wrap gap-2">
              <Button type="submit" disabled={busy || !createCode.trim()}>
                {busy ? "Creating..." : "Save Promotion"}
              </Button>
              <Button
                type="button"
                variant="secondary"
                disabled={busy}
                onClick={() => setShowCreateForm(false)}
              >
                Cancel
              </Button>
            </div>
          </form>
        </Card>
      ) : null}

      <Card className="p-4 sm:p-5">
        <form onSubmit={handleFilterSubmit} className="flex flex-wrap items-end gap-3">
          <div className="min-w-[200px] flex-1">
            <Input
              id="promo-search-code"
              label="Search promo code"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder="Code (e.g. FRESH10)"
            />
          </div>
          <div>
            <label
              htmlFor="promo-status-filter"
              className="mb-1.5 block text-xs font-semibold uppercase tracking-wide text-stone-600"
            >
              Status
            </label>
            <select
              id="promo-status-filter"
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value as "" | PromotionLifecycleStatus)}
              className="h-10 rounded-xl border border-stone-300 bg-white px-3 text-sm text-stone-900"
            >
              {LIFECYCLE_FILTER_OPTIONS.map((opt) => (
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

      {listError ? (
        <p
          role="alert"
          className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm font-medium text-red-900"
        >
          {listError}
        </p>
      ) : null}

      {actionError ? (
        <p
          role="alert"
          className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm font-medium text-red-900"
        >
          {actionError}
        </p>
      ) : null}

      {statusMessage ? (
        <p
          role="status"
          className="rounded-xl border border-brand-600/25 bg-brand-100 px-4 py-3 text-sm font-medium text-brand-900"
        >
          {statusMessage}
        </p>
      ) : null}

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.35fr)]">
        <Card className="p-4 sm:p-5">
          <h2 className="mb-3 text-base font-bold text-stone-900">
            Campaigns ({totalPromotions})
          </h2>
          {isLoading ? (
            <p className="py-8 text-sm text-stone-500">Loading promotions...</p>
          ) : promotions.length === 0 ? (
            <p className="py-8 text-sm text-stone-500">No promotions match this filter.</p>
          ) : (
            <ul className="space-y-2.5">
              {promotions.map((promo) => {
                const active = promo.id === selectedId;
                return (
                  <li key={promo.id}>
                    <button
                      type="button"
                      onClick={() => void handleSelectPromotion(promo)}
                      className={`w-full rounded-xl border p-3.5 text-left transition-colors ${
                        active
                          ? "border-brand-600 bg-brand-50/60"
                          : "border-stone-200 bg-white hover:border-stone-300"
                      }`}
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-mono text-sm font-bold text-stone-900">
                          {promo.code}
                        </span>
                        <Badge tone={lifecycleStatusTone(promo.lifecycle_status)}>
                          {formatLifecycleStatusLabel(promo.lifecycle_status)}
                        </Badge>
                      </div>
                      <p className="mt-1 text-xs font-medium text-stone-700">
                        {formatDiscountSummary({
                          discountType: promo.discount_type,
                          discountValue: promo.discount_value,
                          maxDiscountEur: promo.max_discount_eur,
                        })}{" "}
                        · Min {formatEur(promo.min_order_eur)}
                      </p>
                      <p className="mt-1 text-xs text-stone-500">
                        Uses: {promo.current_uses}
                        {promo.max_total_uses !== null && promo.max_total_uses !== undefined
                          ? ` / ${promo.max_total_uses}`
                          : " / ∞"}{" "}
                        · Ends {formatDateTimeDublin(promo.ends_at)}
                      </p>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </Card>

        <Card className="space-y-5 p-5 sm:p-6">
          {selectedDetail ? (
            <>
              <div className="flex flex-wrap items-start justify-between gap-3 border-b border-stone-200 pb-4">
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <h2 className="font-mono text-xl font-bold text-stone-900">
                      {selectedDetail.promotion.code}
                    </h2>
                    <Badge tone={lifecycleStatusTone(selectedDetail.promotion.lifecycle_status)}>
                      {formatLifecycleStatusLabel(selectedDetail.promotion.lifecycle_status)}
                    </Badge>
                  </div>
                  <p className="mt-1 text-xs text-stone-600">
                    {formatDiscountSummary({
                      discountType: selectedDetail.promotion.discount_type,
                      discountValue: selectedDetail.promotion.discount_value,
                      maxDiscountEur: selectedDetail.promotion.max_discount_eur,
                    })}{" "}
                    · {selectedDetail.promotion.max_uses_per_customer} per customer
                  </p>
                </div>
                <Button
                  type="button"
                  variant={selectedDetail.promotion.is_active ? "secondary" : "primary"}
                  disabled={busy}
                  onClick={() => void handleToggleActive(selectedDetail.promotion)}
                >
                  {selectedDetail.promotion.is_active ? "Pause Promotion" : "Activate Promotion"}
                </Button>
              </div>

              <dl className="grid gap-3 rounded-xl bg-stone-50 p-3.5 text-xs sm:grid-cols-3">
                <div>
                  <dt className="text-stone-500">Global Uses</dt>
                  <dd className="mt-0.5 font-semibold text-stone-900">
                    {selectedDetail.promotion.current_uses}
                    {selectedDetail.promotion.max_total_uses !== null &&
                    selectedDetail.promotion.max_total_uses !== undefined
                      ? ` / ${selectedDetail.promotion.max_total_uses}`
                      : " (Unlimited)"}
                  </dd>
                </div>
                <div>
                  <dt className="text-stone-500">Recorded Redemptions</dt>
                  <dd className="mt-0.5 font-semibold text-stone-900">
                    {selectedDetail.redemption_count}
                  </dd>
                </div>
                <div>
                  <dt className="text-stone-500">Total Discount Granted</dt>
                  <dd className="mt-0.5 font-semibold text-stone-900">
                    {formatEur(selectedDetail.total_discount_granted_eur)}
                  </dd>
                </div>
              </dl>

              <form onSubmit={handleUpdatePromotion} className="space-y-3 border-t border-stone-200 pt-4">
                <h3 className="text-sm font-bold text-stone-900">Edit Promotion Rules</h3>
                <div className="grid gap-3 sm:grid-cols-3">
                  <div>
                    <label
                      htmlFor="edit-promo-type"
                      className="mb-1.5 block text-sm font-medium text-stone-900"
                    >
                      Edit discount type
                    </label>
                    <select
                      id="edit-promo-type"
                      value={editType}
                      onChange={(e) => setEditType(e.target.value as DiscountType)}
                      disabled={busy}
                      className="h-11 w-full rounded-lg border border-stone-300 bg-white px-3 text-sm text-stone-900"
                    >
                      <option value="PERCENTAGE">Percentage (%)</option>
                      <option value="FIXED_AMOUNT">Fixed Amount (€)</option>
                    </select>
                  </div>
                  <Input
                    id="edit-promo-value"
                    label="Edit discount value"
                    value={editValue}
                    onChange={(e) => setEditValue(e.target.value)}
                    disabled={busy}
                    required
                  />
                  <Input
                    id="edit-promo-min-order"
                    label="Edit min order (EUR)"
                    value={editMinOrder}
                    onChange={(e) => setEditMinOrder(e.target.value)}
                    disabled={busy}
                    required
                  />
                </div>

                <div className="grid gap-3 sm:grid-cols-3">
                  <Input
                    id="edit-promo-max-discount"
                    label="Edit max discount (EUR)"
                    value={editMaxDiscount}
                    onChange={(e) => setEditMaxDiscount(e.target.value)}
                    placeholder="None"
                    disabled={busy}
                  />
                  <Input
                    id="edit-promo-max-total"
                    label="Edit max total uses"
                    type="number"
                    min={Math.max(1, selectedDetail.promotion.current_uses)}
                    value={editMaxTotalUses}
                    onChange={(e) => setEditMaxTotalUses(e.target.value)}
                    placeholder="Unlimited"
                    disabled={busy}
                  />
                  <Input
                    id="edit-promo-max-cust"
                    label="Edit max uses / customer"
                    type="number"
                    min={1}
                    value={editMaxPerCust}
                    onChange={(e) => setEditMaxPerCust(e.target.value)}
                    disabled={busy}
                    required
                  />
                </div>

                <div className="grid gap-3 sm:grid-cols-2">
                  <Input
                    id="edit-promo-starts"
                    label="Edit starts at"
                    type="datetime-local"
                    value={editStartsAt}
                    onChange={(e) => setEditStartsAt(e.target.value)}
                    disabled={busy}
                    required
                  />
                  <Input
                    id="edit-promo-ends"
                    label="Edit ends at"
                    type="datetime-local"
                    value={editEndsAt}
                    onChange={(e) => setEditEndsAt(e.target.value)}
                    disabled={busy}
                    required
                  />
                </div>

                <Button type="submit" variant="secondary" disabled={busy}>
                  {busy ? "Saving..." : "Save Changes"}
                </Button>
              </form>

              <div className="space-y-3 border-t border-stone-200 pt-4">
                <div className="flex items-center justify-between">
                  <h3 className="text-sm font-bold text-stone-900">Redemption Ledger</h3>
                  {isLoadingDetail ? (
                    <span className="text-xs text-stone-500">Refreshing...</span>
                  ) : null}
                </div>

                {redemptions && redemptions.items.length > 0 ? (
                  <>
                    <div className="overflow-x-auto rounded-xl border border-stone-200">
                      <table className="min-w-full divide-y divide-stone-200 text-left text-xs">
                        <thead className="bg-stone-50 text-stone-600">
                          <tr>
                            <th className="px-3 py-2 font-semibold">Order #</th>
                            <th className="px-3 py-2 font-semibold">Customer</th>
                            <th className="px-3 py-2 font-semibold">Order Status</th>
                            <th className="px-3 py-2 font-semibold">Discount</th>
                            <th className="px-3 py-2 font-semibold">Redeemed</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-stone-100 bg-white">
                          {redemptions.items.map((row) => (
                            <tr key={row.id}>
                              <td className="px-3 py-2 font-mono font-semibold text-brand-700">
                                <Link
                                  href={`/admin/orders?order=${row.order_id}`}
                                  className="underline underline-offset-2"
                                >
                                  {row.order_number}
                                </Link>
                              </td>
                              <td className="px-3 py-2 text-stone-700">{row.customer_email}</td>
                              <td className="px-3 py-2 text-stone-600">{row.order_status}</td>
                              <td className="px-3 py-2 font-semibold text-stone-900">
                                {formatEur(row.discount_applied_eur)}
                              </td>
                              <td className="px-3 py-2 text-stone-500">
                                {formatDateTimeDublin(row.created_at)}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>

                    {redemptions.total > redemptions.limit ? (
                      <div className="flex items-center justify-between text-xs text-stone-600">
                        <span>
                          Showing {redemptions.offset + 1}–
                          {Math.min(
                            redemptions.offset + redemptions.items.length,
                            redemptions.total,
                          )}{" "}
                          of {redemptions.total}
                        </span>
                        <div className="flex gap-2">
                          <Button
                            type="button"
                            variant="secondary"
                            disabled={redemptionsOffset <= 0 || isLoadingDetail}
                            onClick={() =>
                              void loadSelectedPromoDetails(
                                selectedDetail.promotion.id,
                                Math.max(0, redemptionsOffset - 10),
                              )
                            }
                          >
                            Previous
                          </Button>
                          <Button
                            type="button"
                            variant="secondary"
                            disabled={
                              redemptionsOffset + redemptions.items.length >= redemptions.total ||
                              isLoadingDetail
                            }
                            onClick={() =>
                              void loadSelectedPromoDetails(
                                selectedDetail.promotion.id,
                                redemptionsOffset + 10,
                              )
                            }
                          >
                            Next
                          </Button>
                        </div>
                      </div>
                    ) : null}
                  </>
                ) : (
                  <p className="rounded-xl bg-stone-50 px-3.5 py-3 text-xs text-stone-500">
                    No redemptions recorded yet for {selectedDetail.promotion.code}.
                  </p>
                )}
              </div>
            </>
          ) : (
            <p className="py-8 text-sm text-stone-500">
              Select a promotion campaign to view metrics, edit rules, or inspect redemptions.
            </p>
          )}
        </Card>
      </div>
    </div>
  );
}
