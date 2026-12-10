"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { parseBffError } from "@/components/admin/catalogue/admin-catalogue-helpers";
import { Badge, type BadgeTone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type {
  CatalogueEnrichmentDetailResponse,
  CatalogueEnrichmentFieldResponse,
  CatalogueEnrichmentListResponse,
  CatalogueEnrichmentSummaryResponse,
  EnrichableFieldName,
  EnrichmentFieldReviewDecision,
  EnrichmentFieldReviewStatus,
  EnrichmentStatus,
  MarketRelevance,
  ProductResponse,
} from "@/lib/admin-catalogue/types";

export interface CatalogueEnrichmentPanelProps {
  products: ProductResponse[];
  onSessionExpired: () => void;
  onCatalogUpdated: () => void;
  onStatusNotice: (message: string) => void;
}

const ENRICHMENT_PAGE_SIZE = 20;

const FIELD_LABELS: Record<EnrichableFieldName, string> = {
  name: "Product Display Name",
  brand: "Brand",
  description: "Description",
  ingredients_text: "Ingredients",
  allergens: "Allergens",
  dietary_tags: "Dietary Tags",
  nutrition_info: "Nutrition Information",
  image: "Product Image",
};

const MARKET_RELEVANCE_BADGES: Record<MarketRelevance, { label: string; tone: BadgeTone }> = {
  IRISH_MARKET: { label: "Irish Market", tone: "brand" },
  UK_AND_COMMON_MARKET: { label: "UK / Common Market", tone: "amber" },
  NON_IRISH_KNOWN: { label: "Other Declared Market", tone: "neutral" },
  UNKNOWN: { label: "Market Unknown", tone: "neutral" },
};

const STATUS_BADGES: Record<EnrichmentStatus, { label: string; tone: BadgeTone }> = {
  PENDING: { label: "Pending Review", tone: "amber" },
  PARTIALLY_APPROVED: { label: "Partially Approved", tone: "brand" },
  APPROVED: { label: "Approved", tone: "brand" },
  REJECTED: { label: "Rejected", tone: "red" },
  SUPERSEDED: { label: "Superseded", tone: "neutral" },
  FAILED: { label: "Fetch Failed", tone: "red" },
  RETRYING: { label: "Retrying", tone: "amber" },
};

const FIELD_REVIEW_BADGES: Record<EnrichmentFieldReviewStatus, { label: string; tone: BadgeTone }> = {
  PENDING: { label: "Pending", tone: "amber" },
  APPROVED: { label: "Approved", tone: "brand" },
  REJECTED: { label: "Rejected", tone: "red" },
  INVALID: { label: "Unavailable / Invalid", tone: "neutral" },
};

function formatFieldValue(value: unknown): string {
  if (value === null || value === undefined) {
    return "— (Not set)";
  }
  if (Array.isArray(value)) {
    return value.length > 0 ? value.join(", ") : "— (None)";
  }
  if (typeof value === "object") {
    return JSON.stringify(value, null, 2);
  }
  const text = String(value).trim();
  return text || "— (Empty)";
}

export function CatalogueEnrichmentPanel({
  products,
  onSessionExpired,
  onCatalogUpdated,
  onStatusNotice,
}: CatalogueEnrichmentPanelProps) {
  const [queueItems, setQueueItems] = useState<CatalogueEnrichmentSummaryResponse[]>([]);
  const [totalQueue, setTotalQueue] = useState(0);
  const [page, setPage] = useState(1);

  const [statusFilter, setStatusFilter] = useState<string>("");
  const [relevanceFilter, setRelevanceFilter] = useState<string>("");
  const [searchInput, setSearchInput] = useState("");
  const [appliedSearch, setAppliedSearch] = useState("");

  const [selectedProductId, setSelectedProductId] = useState("");
  const [barcodeInput, setBarcodeInput] = useState("");
  const [refreshExisting, setRefreshExisting] = useState(false);

  const [activeDetail, setActiveDetail] = useState<CatalogueEnrichmentDetailResponse | null>(null);
  const [pendingDecisions, setPendingDecisions] = useState<
    Partial<Record<EnrichableFieldName, "APPROVE" | "REJECT">>
  >({});

  const [isLoadingQueue, setIsLoadingQueue] = useState(true);
  const [isLoadingDetail, setIsLoadingDetail] = useState(false);
  const [isTriggering, setIsTriggering] = useState(false);
  const [isSubmittingReview, setIsSubmittingReview] = useState(false);
  const [retryingId, setRetryingId] = useState<string | null>(null);
  const [panelError, setPanelError] = useState<string | null>(null);

  const loadQueue = useCallback(async () => {
    setIsLoadingQueue(true);
    setPanelError(null);
    try {
      const params = new URLSearchParams({
        page: String(page),
        page_size: String(ENRICHMENT_PAGE_SIZE),
      });
      if (statusFilter) {
        params.set("status", statusFilter);
      }
      if (relevanceFilter) {
        params.set("market_relevance", relevanceFilter);
      }
      if (appliedSearch) {
        params.set("search", appliedSearch);
      }
      const resp = await fetch(`/api/admin/catalogue/enrichments?${params.toString()}`, {
        method: "GET",
        credentials: "same-origin",
      });
      if (resp.status === 401) {
        onSessionExpired();
        return;
      }
      if (!resp.ok) {
        const err = await parseBffError(resp, "Unable to load enrichment queue.");
        setPanelError(err.message);
        return;
      }
      const data = (await resp.json()) as CatalogueEnrichmentListResponse;
      setQueueItems(data.items);
      setTotalQueue(data.total);
    } catch {
      setPanelError("Network error while loading catalogue enrichment queue.");
    } finally {
      setIsLoadingQueue(false);
    }
  }, [appliedSearch, onSessionExpired, page, relevanceFilter, statusFilter]);

  useEffect(() => {
    void loadQueue();
  }, [loadQueue]);

  async function loadDetail(enrichmentId: string) {
    setIsLoadingDetail(true);
    setPanelError(null);
    try {
      const resp = await fetch(`/api/admin/catalogue/enrichments/${enrichmentId}`, {
        method: "GET",
        credentials: "same-origin",
      });
      if (resp.status === 401) {
        onSessionExpired();
        return;
      }
      if (!resp.ok) {
        const err = await parseBffError(resp, "Unable to load enrichment details.");
        setPanelError(err.message);
        return;
      }
      const detail = (await resp.json()) as CatalogueEnrichmentDetailResponse;
      setActiveDetail(detail);
      setPendingDecisions({});
    } catch {
      setPanelError("Network error while loading enrichment comparison.");
    } finally {
      setIsLoadingDetail(false);
    }
  }

  async function handleTriggerSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (isTriggering) {
      return;
    }
    const cleanBarcode = barcodeInput.trim();
    if (!selectedProductId && !cleanBarcode) {
      setPanelError("Select an internal product or enter an EAN-8 / UPC-A / EAN-13 barcode.");
      return;
    }

    setIsTriggering(true);
    setPanelError(null);
    try {
      const payload: Record<string, unknown> = {
        refresh: refreshExisting,
      };
      if (selectedProductId) {
        payload.product_id = selectedProductId;
      }
      if (cleanBarcode) {
        payload.barcode = cleanBarcode;
      }
      const resp = await fetch("/api/admin/catalogue/enrichments", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (resp.status === 401) {
        onSessionExpired();
        return;
      }
      if (!resp.ok) {
        const err = await parseBffError(resp, "Unable to trigger catalogue enrichment.");
        setPanelError(err.message);
        return;
      }
      const staged = (await resp.json()) as CatalogueEnrichmentDetailResponse;
      setActiveDetail(staged);
      setPendingDecisions({});
      onStatusNotice(
        staged.status === "FAILED"
          ? `Lookup failed and was logged for retry (${staged.barcode}).`
          : `Staged Open Food Facts enrichment for review (${staged.barcode}).`,
      );
      await loadQueue();
    } catch {
      setPanelError("Network error while fetching external enrichment.");
    } finally {
      setIsTriggering(false);
    }
  }

  function handleSelectDecision(fieldName: EnrichableFieldName, decision: "APPROVE" | "REJECT") {
    setPendingDecisions((prev) => {
      if (prev[fieldName] === decision) {
        const next = { ...prev };
        delete next[fieldName];
        return next;
      }
      return { ...prev, [fieldName]: decision };
    });
  }

  async function handleApplyDecisions() {
    if (!activeDetail || isSubmittingReview) {
      return;
    }
    const entries = Object.entries(pendingDecisions).filter(
      (pair): pair is [EnrichableFieldName, "APPROVE" | "REJECT"] => pair[1] !== undefined,
    );
    if (entries.length === 0) {
      return;
    }

    const decisions: EnrichmentFieldReviewDecision[] = entries.map(([fieldName, decision]) => ({
      field_name: fieldName,
      decision,
    }));

    setIsSubmittingReview(true);
    setPanelError(null);
    try {
      const resp = await fetch(`/api/admin/catalogue/enrichments/${activeDetail.id}/review`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ decisions }),
      });
      if (resp.status === 401) {
        onSessionExpired();
        return;
      }
      if (!resp.ok) {
        const err = await parseBffError(resp, "Unable to apply enrichment review decisions.");
        setPanelError(err.message);
        return;
      }
      const updated = (await resp.json()) as CatalogueEnrichmentDetailResponse;
      setActiveDetail(updated);
      setPendingDecisions({});
      onCatalogUpdated();
      onStatusNotice(
        `Saved review decisions for ${updated.product?.name ?? updated.barcode} (${updated.status}).`,
      );
      await loadQueue();
    } catch {
      setPanelError("Network error while saving review decisions.");
    } finally {
      setIsSubmittingReview(false);
    }
  }

  async function handleRejectRemaining() {
    if (!activeDetail || isSubmittingReview) {
      return;
    }
    setIsSubmittingReview(true);
    setPanelError(null);
    try {
      const resp = await fetch(`/api/admin/catalogue/enrichments/${activeDetail.id}/reject`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
      });
      if (resp.status === 401) {
        onSessionExpired();
        return;
      }
      if (!resp.ok) {
        const err = await parseBffError(resp, "Unable to reject remaining enrichment fields.");
        setPanelError(err.message);
        return;
      }
      const updated = (await resp.json()) as CatalogueEnrichmentDetailResponse;
      setActiveDetail(updated);
      setPendingDecisions({});
      onStatusNotice(`Rejected remaining pending fields for ${updated.barcode}.`);
      await loadQueue();
    } catch {
      setPanelError("Network error while rejecting enrichment fields.");
    } finally {
      setIsSubmittingReview(false);
    }
  }

  async function handleRetry(enrichmentId: string) {
    if (retryingId) {
      return;
    }
    setRetryingId(enrichmentId);
    setPanelError(null);
    try {
      const resp = await fetch(`/api/admin/catalogue/enrichments/${enrichmentId}/retry`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
      });
      if (resp.status === 401) {
        onSessionExpired();
        return;
      }
      if (!resp.ok) {
        const err = await parseBffError(resp, "Unable to retry enrichment lookup.");
        setPanelError(err.message);
        return;
      }
      const updated = (await resp.json()) as CatalogueEnrichmentDetailResponse;
      setActiveDetail(updated);
      setPendingDecisions({});
      onStatusNotice(
        updated.status === "FAILED"
          ? `Retry failed again for ${updated.barcode}.`
          : `Recovered enrichment lookup for ${updated.barcode}.`,
      );
      await loadQueue();
    } catch {
      setPanelError("Network error while retrying enrichment lookup.");
    } finally {
      setRetryingId(null);
    }
  }

  const selectedDecisionCount = Object.keys(pendingDecisions).length;
  const totalPages = Math.max(1, Math.ceil(totalQueue / ENRICHMENT_PAGE_SIZE));

  return (
    <div className="mt-5 space-y-6">
      <div className="rounded-xl border border-stone-200 bg-stone-50 p-4 sm:p-5">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <h2 className="text-base font-bold text-stone-900">
              Stage External Catalogue Enrichment
            </h2>
            <p className="mt-1 text-xs text-stone-600">
              External data from Open Food Facts is staged for field-by-field manager review.
              Internal pricing, VAT, DRS deposits, stock, and supplier costs are never modified.
            </p>
          </div>
          <Badge tone="neutral">ODbL-1.0 · Manual Approval Required</Badge>
        </div>

        <form onSubmit={(e) => void handleTriggerSubmit(e)} className="mt-4 grid gap-3 sm:grid-cols-4">
          <div className="sm:col-span-2">
            <label
              htmlFor="enrichment-product-select"
              className="mb-1 block text-xs font-semibold text-stone-700"
            >
              Internal Product (Optional if Barcode Supplied)
            </label>
            <select
              id="enrichment-product-select"
              value={selectedProductId}
              onChange={(e) => setSelectedProductId(e.target.value)}
              className="w-full rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900"
            >
              <option value="">Match automatically by barcode</option>
              {products.map((product) => (
                <option key={product.id} value={product.id}>
                  {product.name} ({product.sku}
                  {product.barcode ? ` · ${product.barcode}` : ""})
                </option>
              ))}
            </select>
          </div>

          <div>
            <label
              htmlFor="enrichment-barcode-input"
              className="mb-1 block text-xs font-semibold text-stone-700"
            >
              EAN-8 / UPC-A / EAN-13 Barcode
            </label>
            <input
              id="enrichment-barcode-input"
              type="text"
              inputMode="numeric"
              autoCorrect="off"
              autoCapitalize="none"
              spellCheck={false}
              value={barcodeInput}
              onChange={(e) => setBarcodeInput(e.target.value)}
              placeholder="e.g. 5391516590013"
              className="w-full rounded-lg border border-stone-300 bg-white px-3 py-2 font-mono text-sm text-stone-900"
            />
          </div>

          <div className="flex flex-col justify-end gap-2">
            <label className="flex items-center gap-2 text-xs font-medium text-stone-700">
              <input
                type="checkbox"
                checked={refreshExisting}
                onChange={(e) => setRefreshExisting(e.target.checked)}
                className="h-4 w-4 rounded border-stone-300 accent-brand-600"
              />
              Refresh existing pending draft
            </label>
            <Button type="submit" variant="primary" disabled={isTriggering}>
              {isTriggering ? "Fetching Open Food Facts..." : "Fetch & Stage"}
            </Button>
          </div>
        </form>
      </div>

      {panelError ? (
        <div
          role="alert"
          className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-900"
        >
          {panelError}
        </div>
      ) : null}

      <div className="space-y-3">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div className="flex flex-wrap items-end gap-3">
            <div>
              <label
                htmlFor="enrichment-status-filter"
                className="mb-1 block text-xs font-semibold text-stone-700"
              >
                Status
              </label>
              <select
                id="enrichment-status-filter"
                value={statusFilter}
                onChange={(e) => {
                  setStatusFilter(e.target.value);
                  setPage(1);
                }}
                className="rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900"
              >
                <option value="">All statuses</option>
                <option value="PENDING">Pending Review</option>
                <option value="PARTIALLY_APPROVED">Partially Approved</option>
                <option value="APPROVED">Approved</option>
                <option value="REJECTED">Rejected</option>
                <option value="FAILED">Failed</option>
                <option value="RETRYING">Retrying</option>
                <option value="SUPERSEDED">Superseded</option>
              </select>
            </div>

            <div>
              <label
                htmlFor="enrichment-relevance-filter"
                className="mb-1 block text-xs font-semibold text-stone-700"
              >
                Market Relevance
              </label>
              <select
                id="enrichment-relevance-filter"
                value={relevanceFilter}
                onChange={(e) => {
                  setRelevanceFilter(e.target.value);
                  setPage(1);
                }}
                className="rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900"
              >
                <option value="">All markets</option>
                <option value="IRISH_MARKET">Irish Market</option>
                <option value="UK_AND_COMMON_MARKET">UK / Common Market</option>
                <option value="NON_IRISH_KNOWN">Other Declared Market</option>
                <option value="UNKNOWN">Unknown</option>
              </select>
            </div>

            <form
              onSubmit={(e) => {
                e.preventDefault();
                setAppliedSearch(searchInput.trim());
                setPage(1);
              }}
              className="flex items-end gap-2"
            >
              <div>
                <label
                  htmlFor="enrichment-search-input"
                  className="mb-1 block text-xs font-semibold text-stone-700"
                >
                  Search Barcode / Product
                </label>
                <input
                  id="enrichment-search-input"
                  type="search"
                  value={searchInput}
                  onChange={(e) => setSearchInput(e.target.value)}
                  placeholder="Barcode or product..."
                  className="rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900"
                />
              </div>
              <Button type="submit" variant="secondary">
                Filter
              </Button>
            </form>
          </div>

          <p className="text-xs text-stone-600">{totalQueue} staged records</p>
        </div>

        <div
          tabIndex={0}
          role="region"
          aria-label="Staged catalogue enrichments"
          className="overflow-x-auto rounded-xl border border-stone-200 bg-white"
        >
          <table className="w-full border-collapse text-left text-sm">
            <caption className="sr-only">
              Staged Open Food Facts catalogue enrichment records awaiting or completed review
            </caption>
            <thead className="bg-stone-50 text-xs font-semibold uppercase tracking-wide text-stone-600">
              <tr>
                <th scope="col" className="px-4 py-3">
                  Product / Barcode
                </th>
                <th scope="col" className="px-4 py-3">
                  Sales Market Relevance
                </th>
                <th scope="col" className="px-4 py-3">
                  Provider
                </th>
                <th scope="col" className="px-4 py-3">
                  Fetched
                </th>
                <th scope="col" className="px-4 py-3">
                  Review Status
                </th>
                <th scope="col" className="px-4 py-3 text-right">
                  Actions
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-stone-200">
              {isLoadingQueue ? (
                <tr>
                  <td colSpan={6} className="px-4 py-6 text-center text-stone-500">
                    Loading enrichment queue...
                  </td>
                </tr>
              ) : queueItems.length === 0 ? (
                <tr>
                  <td colSpan={6} className="px-4 py-6 text-center text-stone-500">
                    No staged enrichment records match the current filters.
                  </td>
                </tr>
              ) : (
                queueItems.map((item) => {
                  const relevanceMeta = MARKET_RELEVANCE_BADGES[item.market_relevance];
                  const statusMeta = STATUS_BADGES[item.status];
                  return (
                    <tr key={item.id} className="hover:bg-stone-50/70">
                      <th scope="row" className="px-4 py-3 font-normal">
                        <div className="font-semibold text-stone-900">
                          {item.product?.name ?? "Unlinked Product"}
                        </div>
                        <div className="font-mono text-xs text-stone-600">
                          {item.barcode}
                          {item.product ? ` · ${item.product.sku}` : ""}
                        </div>
                      </th>
                      <td className="px-4 py-3">
                        <Badge tone={relevanceMeta.tone}>{relevanceMeta.label}</Badge>
                        {item.source_countries_raw ? (
                          <div className="mt-1 text-xs text-stone-500">
                            Declared: {item.source_countries_raw}
                          </div>
                        ) : null}
                      </td>
                      <td className="px-4 py-3 text-xs text-stone-700">
                        <div>{item.provider}</div>
                        <div className="text-stone-500">{item.database_license}</div>
                      </td>
                      <td className="whitespace-nowrap px-4 py-3 text-xs text-stone-600">
                        {new Date(item.fetched_at).toLocaleString()}
                      </td>
                      <td className="px-4 py-3">
                        <Badge tone={statusMeta.tone}>{statusMeta.label}</Badge>
                        <div className="mt-1 text-xs text-stone-500">
                          {item.approved_field_count} approved · {item.rejected_field_count}{" "}
                          rejected · {item.pending_field_count} pending
                        </div>
                      </td>
                      <td className="whitespace-nowrap px-4 py-3 text-right">
                        <div className="inline-flex items-center gap-2">
                          <Button
                            type="button"
                            variant="secondary"
                            onClick={() => void loadDetail(item.id)}
                          >
                            Review Fields
                          </Button>
                          {item.status === "FAILED" ? (
                            <Button
                              type="button"
                              variant="primary"
                              disabled={retryingId === item.id}
                              onClick={() => void handleRetry(item.id)}
                            >
                              {retryingId === item.id ? "Retrying..." : "Retry"}
                            </Button>
                          ) : null}
                        </div>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>

        {totalPages > 1 ? (
          <div className="flex items-center justify-between text-xs text-stone-600">
            <span>
              Page {page} of {totalPages}
            </span>
            <div className="flex gap-2">
              <Button
                type="button"
                variant="secondary"
                disabled={page <= 1}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
              >
                Previous
              </Button>
              <Button
                type="button"
                variant="secondary"
                disabled={page >= totalPages}
                onClick={() => setPage((p) => p + 1)}
              >
                Next
              </Button>
            </div>
          </div>
        ) : null}
      </div>

      {isLoadingDetail ? (
        <div className="rounded-xl border border-stone-200 bg-white p-6 text-sm text-stone-600">
          Loading field comparison...
        </div>
      ) : activeDetail ? (
        <section
          aria-labelledby="active-enrichment-heading"
          className="space-y-4 rounded-xl border border-brand-600/30 bg-white p-5 shadow-sm"
        >
          <div className="flex flex-wrap items-start justify-between gap-3 border-b border-stone-200 pb-4">
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h3 id="active-enrichment-heading" className="text-lg font-bold text-stone-900">
                  Field-Level Review: {activeDetail.product?.name ?? activeDetail.barcode}
                </h3>
                <Badge tone={STATUS_BADGES[activeDetail.status].tone}>
                  {STATUS_BADGES[activeDetail.status].label}
                </Badge>
                <Badge tone={MARKET_RELEVANCE_BADGES[activeDetail.market_relevance].tone}>
                  {MARKET_RELEVANCE_BADGES[activeDetail.market_relevance].label}
                </Badge>
              </div>
              <p className="mt-1 text-xs text-stone-600">
                Barcode: <span className="font-mono">{activeDetail.barcode}</span> · Source:{" "}
                {activeDetail.database_attribution}
              </p>
              <p className="mt-1 text-xs text-stone-600">
                Sales Markets:{" "}
                {activeDetail.sales_markets_tags.length > 0
                  ? activeDetail.sales_markets_tags.join(", ")
                  : "Not declared"}{" "}
                · Product Origin:{" "}
                {activeDetail.manufacturing_places_raw ||
                  (activeDetail.product_origin_tags.length > 0
                    ? activeDetail.product_origin_tags.join(", ")
                    : "Not declared")}
              </p>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {activeDetail.pending_field_count > 0 ? (
                <Button
                  type="button"
                  variant="secondary"
                  disabled={isSubmittingReview}
                  onClick={() => void handleRejectRemaining()}
                >
                  Reject Remaining
                </Button>
              ) : null}
              <Button
                type="button"
                variant="primary"
                disabled={selectedDecisionCount === 0 || isSubmittingReview}
                onClick={() => void handleApplyDecisions()}
              >
                {isSubmittingReview
                  ? "Applying Decisions..."
                  : `Apply Selected Decisions (${selectedDecisionCount})`}
              </Button>
            </div>
          </div>

          {activeDetail.status === "FAILED" ? (
            <div className="rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-900">
              <p className="font-semibold">
                Upstream failure ({activeDetail.last_error_code ?? "PROVIDER_UNAVAILABLE"})
              </p>
              <p className="mt-1">{activeDetail.last_error_message}</p>
            </div>
          ) : (
            <div className="space-y-3">
              {activeDetail.fields.map((field: CatalogueEnrichmentFieldResponse) => {
                const isPending =
                  field.review_status === "PENDING" && field.validation_status === "VALID";
                const queuedDecision = pendingDecisions[field.field_name];
                const reviewMeta = FIELD_REVIEW_BADGES[field.review_status];

                return (
                  <div
                    key={field.id}
                    data-testid={`enrichment-field-${field.field_name}`}
                    className="grid gap-3 rounded-lg border border-stone-200 p-4 md:grid-cols-[1.1fr_1.4fr_1.4fr_auto] md:items-start"
                  >
                    <div className="space-y-1">
                      <div className="font-semibold text-stone-900">
                        {FIELD_LABELS[field.field_name]}
                      </div>
                      <div className="flex flex-wrap gap-1.5">
                        <Badge tone={reviewMeta.tone}>{reviewMeta.label}</Badge>
                        {field.validation_status !== "VALID" ? (
                          <Badge tone="neutral">{field.validation_status}</Badge>
                        ) : null}
                      </div>
                      {field.validation_errors.length > 0 ? (
                        <ul className="mt-1 list-disc pl-4 text-xs text-red-700">
                          {field.validation_errors.map((errMsg) => (
                            <li key={errMsg}>{errMsg}</li>
                          ))}
                        </ul>
                      ) : null}
                    </div>

                    <div className="rounded-md bg-stone-50 p-2.5 text-xs">
                      <div className="font-semibold uppercase tracking-wide text-stone-500">
                        Current Internal Value
                      </div>
                      <pre className="mt-1 whitespace-pre-wrap break-words font-sans text-stone-800">
                        {formatFieldValue(field.existing_value)}
                      </pre>
                    </div>

                    <div className="rounded-md bg-brand-50/50 p-2.5 text-xs">
                      <div className="font-semibold uppercase tracking-wide text-brand-800">
                        Proposed External Value
                      </div>
                      <pre className="mt-1 whitespace-pre-wrap break-words font-sans text-stone-900">
                        {formatFieldValue(field.proposed_value)}
                      </pre>
                      {field.field_metadata &&
                      typeof field.field_metadata.source_license === "string" ? (
                        <div className="mt-1.5 text-[11px] text-stone-600">
                          License: {field.field_metadata.source_license}
                          {typeof field.field_metadata.source_attribution === "string"
                            ? ` · ${field.field_metadata.source_attribution}`
                            : ""}
                        </div>
                      ) : null}
                    </div>

                    <div className="flex flex-wrap gap-2 md:flex-col">
                      <Button
                        type="button"
                        variant={queuedDecision === "APPROVE" ? "primary" : "secondary"}
                        aria-pressed={queuedDecision === "APPROVE"}
                        disabled={!isPending || isSubmittingReview}
                        onClick={() => handleSelectDecision(field.field_name, "APPROVE")}
                      >
                        Approve
                      </Button>
                      <Button
                        type="button"
                        variant={queuedDecision === "REJECT" ? "primary" : "ghost"}
                        aria-pressed={queuedDecision === "REJECT"}
                        disabled={!isPending || isSubmittingReview}
                        onClick={() => handleSelectDecision(field.field_name, "REJECT")}
                      >
                        Reject
                      </Button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </section>
      ) : null}
    </div>
  );
}
