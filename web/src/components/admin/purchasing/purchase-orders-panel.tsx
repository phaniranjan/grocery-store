"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { PurchaseOrderDetailPanel } from "@/components/admin/purchasing/purchase-order-detail-panel";
import {
  formatEur,
  formatPoStatusLabel,
  parsePurchasingBffError,
  type AdminCatalogueProductOption,
} from "@/components/admin/purchasing/purchasing-helpers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type {
  PurchaseOrderDetailResponse,
  PurchaseOrderListResponse,
  PurchaseOrderStatus,
  PurchaseOrderSummaryResponse,
  SupplierDetailResponse,
  SupplierSummaryResponse,
} from "@/lib/purchasing/types";

export interface PurchaseOrdersPanelProps {
  suppliers: SupplierSummaryResponse[];
  products: AdminCatalogueProductOption[];
  selectedPoId: string | null;
  onSelectPoId: (poId: string | null) => void;
  onRefreshSuppliers: () => Promise<void>;
  onSessionExpired: () => void;
}

interface DraftLineBuilder {
  productId: string;
  orderedQty: string;
  unitCostOverride: string;
}

function StatusPill({ status }: { status: PurchaseOrderStatus }) {
  if (status === "RECEIVED") {
    return <Badge tone="brand">{formatPoStatusLabel(status)}</Badge>;
  }
  if (status === "CANCELLED") {
    return <Badge className="border-red-200 bg-red-50 text-red-900">Cancelled</Badge>;
  }
  if (status === "PARTIALLY_RECEIVED" || status === "SUBMITTED") {
    return <Badge tone="amber">{formatPoStatusLabel(status)}</Badge>;
  }
  return <Badge tone="neutral">{formatPoStatusLabel(status)}</Badge>;
}

export function PurchaseOrdersPanel({
  suppliers,
  products,
  selectedPoId,
  onSelectPoId,
  onRefreshSuppliers,
  onSessionExpired,
}: PurchaseOrdersPanelProps) {
  const [statusFilter, setStatusFilter] = useState<"" | PurchaseOrderStatus>("");
  const [searchQuery, setSearchQuery] = useState("");
  const [orders, setOrders] = useState<PurchaseOrderSummaryResponse[]>([]);
  const [totalOrders, setTotalOrders] = useState(0);
  const [isLoadingList, setIsLoadingList] = useState(true);

  const [selectedPoDetail, setSelectedPoDetail] = useState<PurchaseOrderDetailResponse | null>(null);
  const [isLoadingDetail, setIsLoadingDetail] = useState(false);

  // Create manual draft PO form
  const [showCreatePo, setShowCreatePo] = useState(false);
  const [newSupplierId, setNewSupplierId] = useState("");
  const [supplierProductsCache, setSupplierProductsCache] =
    useState<SupplierDetailResponse | null>(null);
  const [newPoNotes, setNewPoNotes] = useState("");
  const [newLines, setNewLines] = useState<DraftLineBuilder[]>([
    { productId: "", orderedQty: "10", unitCostOverride: "" },
  ]);

  // Low-stock draft generator
  const [lowStockSupplierId, setLowStockSupplierId] = useState("");
  const [showLowStockForm, setShowLowStockForm] = useState(false);

  const [isBusy, setIsBusy] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);

  const activeSuppliers = suppliers.filter((s) => s.is_active);

  useEffect(() => {
    if (!newSupplierId && activeSuppliers[0]) {
      setNewSupplierId(activeSuppliers[0].id);
    }
    if (!lowStockSupplierId && activeSuppliers[0]) {
      setLowStockSupplierId(activeSuppliers[0].id);
    }
  }, [activeSuppliers, lowStockSupplierId, newSupplierId]);

  useEffect(() => {
    if (products[0]) {
      setNewLines((prev) =>
        prev.map((line) => (line.productId ? line : { ...line, productId: products[0]!.id })),
      );
    }
  }, [products]);

  const loadOrders = useCallback(async () => {
    setIsLoadingList(true);
    setErrorMessage(null);
    try {
      const params = new URLSearchParams({ limit: "25", offset: "0" });
      if (statusFilter) {
        params.set("status", statusFilter);
      }
      if (searchQuery.trim()) {
        params.set("q", searchQuery.trim());
      }
      const response = await fetch(`/api/admin/purchasing/purchase-orders?${params.toString()}`, {
        method: "GET",
        credentials: "same-origin",
      });
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        setErrorMessage(await parsePurchasingBffError(response, "Unable to load purchase orders."));
        return;
      }
      const data = (await response.json()) as PurchaseOrderListResponse;
      setOrders(data.items);
      setTotalOrders(data.total);
    } catch {
      setErrorMessage("Network error while loading purchase orders.");
    } finally {
      setIsLoadingList(false);
    }
  }, [onSessionExpired, searchQuery, statusFilter]);

  const loadPoDetail = useCallback(
    async (poId: string) => {
      setIsLoadingDetail(true);
      try {
        const response = await fetch(`/api/admin/purchasing/purchase-orders/${poId}`, {
          method: "GET",
          credentials: "same-origin",
        });
        if (response.status === 401) {
          onSessionExpired();
          return;
        }
        if (!response.ok) {
          setErrorMessage(
            await parsePurchasingBffError(response, "Unable to load purchase order details."),
          );
          return;
        }
        const data = (await response.json()) as PurchaseOrderDetailResponse;
        setSelectedPoDetail(data);
      } catch {
        setErrorMessage("Network error while loading purchase order details.");
      } finally {
        setIsLoadingDetail(false);
      }
    },
    [onSessionExpired],
  );

  useEffect(() => {
    void loadOrders();
  }, [loadOrders]);

  useEffect(() => {
    if (selectedPoId) {
      void loadPoDetail(selectedPoId);
    } else {
      setSelectedPoDetail(null);
    }
  }, [loadPoDetail, selectedPoId]);

  useEffect(() => {
    if (!showCreatePo || !newSupplierId) {
      return;
    }
    let cancelled = false;
    void (async () => {
      try {
        const resp = await fetch(`/api/admin/purchasing/suppliers/${newSupplierId}`, {
          method: "GET",
          credentials: "same-origin",
        });
        if (!cancelled && resp.ok) {
          setSupplierProductsCache((await resp.json()) as SupplierDetailResponse);
        }
      } catch {
        // Optional helper cache
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [newSupplierId, showCreatePo]);

  async function handleCreateManualDraft(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!newSupplierId) {
      return;
    }
    setErrorMessage(null);
    setStatusMessage(null);
    setIsBusy(true);
    try {
      const response = await fetch("/api/admin/purchasing/purchase-orders", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          supplier_id: newSupplierId,
          notes: newPoNotes.trim() || null,
          items: newLines.map((line) => ({
            product_id: line.productId,
            ordered_qty: line.orderedQty.trim(),
            ...(line.unitCostOverride.trim()
              ? { unit_cost_excl_vat_override: line.unitCostOverride.trim() }
              : {}),
          })),
        }),
      });
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        setErrorMessage(
          await parsePurchasingBffError(response, "Unable to create draft purchase order."),
        );
        return;
      }
      const created = (await response.json()) as PurchaseOrderDetailResponse;
      setShowCreatePo(false);
      setNewPoNotes("");
      setStatusMessage(`Created draft purchase order ${created.po_number} for review.`);
      setSelectedPoDetail(created);
      onSelectPoId(created.id);
      await Promise.all([loadOrders(), onRefreshSuppliers()]);
    } catch {
      setErrorMessage("Network error while creating draft purchase order.");
    } finally {
      setIsBusy(false);
    }
  }

  async function handleGenerateFromLowStock(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!lowStockSupplierId) {
      return;
    }
    setErrorMessage(null);
    setStatusMessage(null);
    setIsBusy(true);
    try {
      const response = await fetch("/api/admin/purchasing/purchase-orders/from-low-stock", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ supplier_id: lowStockSupplierId }),
      });
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        setErrorMessage(
          await parsePurchasingBffError(
            response,
            "Unable to generate low-stock draft purchase order.",
          ),
        );
        return;
      }
      const created = (await response.json()) as PurchaseOrderDetailResponse;
      setShowLowStockForm(false);
      setStatusMessage(
        `Generated draft ${created.po_number} from low-stock items. Review quantities and click Submit PO when ready.`,
      );
      setSelectedPoDetail(created);
      onSelectPoId(created.id);
      await Promise.all([loadOrders(), onRefreshSuppliers()]);
    } catch {
      setErrorMessage("Network error while generating low-stock purchase order.");
    } finally {
      setIsBusy(false);
    }
  }

  async function handlePoUpdated(updated: PurchaseOrderDetailResponse) {
    setErrorMessage(null);
    setStatusMessage(null);
    setSelectedPoDetail(updated);
    await Promise.all([loadOrders(), onRefreshSuppliers()]);
  }

  const productOptionsForNewPo =
    supplierProductsCache && supplierProductsCache.products.length > 0
      ? supplierProductsCache.products.map((sp) => ({
          id: sp.product_id,
          label: `${sp.sku} — ${sp.product_name} (€${sp.unit_cost_excl_vat})`,
        }))
      : products.map((p) => ({
          id: p.id,
          label: `${p.sku} — ${p.name}`,
        }));

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="flex flex-wrap items-end gap-3">
          <div>
            <label htmlFor="po-search" className="block text-xs font-medium text-stone-700">
              Search POs
            </label>
            <input
              id="po-search"
              type="search"
              value={searchQuery}
              onChange={(event) => setSearchQuery(event.target.value)}
              placeholder="PO number or supplier..."
              className="mt-1 min-h-10 w-56 rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm"
            />
          </div>

          <div>
            <label htmlFor="po-status-filter" className="block text-xs font-medium text-stone-700">
              Status
            </label>
            <select
              id="po-status-filter"
              value={statusFilter}
              onChange={(event) => setStatusFilter(event.target.value as "" | PurchaseOrderStatus)}
              className="mt-1 min-h-10 rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm"
            >
              <option value="">All statuses</option>
              <option value="DRAFT">Draft</option>
              <option value="SUBMITTED">Submitted</option>
              <option value="PARTIALLY_RECEIVED">Partially Received</option>
              <option value="RECEIVED">Received</option>
              <option value="CANCELLED">Cancelled</option>
            </select>
          </div>
        </div>

        <div className="flex flex-wrap gap-2">
          <Button
            type="button"
            variant="secondary"
            disabled={activeSuppliers.length === 0}
            onClick={() => {
              setShowLowStockForm((prev) => !prev);
              setShowCreatePo(false);
            }}
          >
            Draft PO from Low Stock
          </Button>
          <Button
            type="button"
            variant="primary"
            disabled={activeSuppliers.length === 0}
            onClick={() => {
              setShowCreatePo((prev) => !prev);
              setShowLowStockForm(false);
            }}
          >
            New Draft PO
          </Button>
        </div>
      </div>

      {errorMessage ? (
        <div
          role="alert"
          className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800"
        >
          {errorMessage}
        </div>
      ) : null}

      {statusMessage ? (
        <div
          role="status"
          className="rounded-lg border border-brand-200 bg-brand-50 px-4 py-3 text-sm text-brand-900"
        >
          {statusMessage}
        </div>
      ) : null}

      {showLowStockForm ? (
        <Card className="border-brand-200 bg-brand-50/40 p-4">
          <h2 className="text-sm font-semibold text-stone-900">
            Generate Draft Purchase Order from Low Stock
          </h2>
          <p className="mt-1 text-xs text-stone-600">
            Select an active supplier to gather all mapped active SKUs currently at or below safety
            threshold. Generated drafts require manager review before submission.
          </p>
          <form onSubmit={handleGenerateFromLowStock} className="mt-3 flex flex-wrap items-end gap-3">
            <div>
              <label
                htmlFor="low-stock-po-supplier"
                className="block text-xs font-medium text-stone-700"
              >
                Supplier
              </label>
              <select
                id="low-stock-po-supplier"
                value={lowStockSupplierId}
                onChange={(event) => setLowStockSupplierId(event.target.value)}
                className="mt-1 min-h-10 rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm"
              >
                {activeSuppliers.map((sup) => (
                  <option key={sup.id} value={sup.id}>
                    {sup.code} — {sup.name}
                  </option>
                ))}
              </select>
            </div>
            <Button type="submit" disabled={isBusy}>
              {isBusy ? "Generating..." : "Generate Draft PO"}
            </Button>
          </form>
        </Card>
      ) : null}

      {showCreatePo ? (
        <Card className="border-stone-200 bg-stone-50/70 p-5">
          <h2 className="text-base font-semibold text-stone-900">Create Draft Purchase Order</h2>
          <form onSubmit={handleCreateManualDraft} className="mt-4 space-y-4">
            <div className="grid gap-4 sm:grid-cols-2">
              <div>
                <label htmlFor="new-po-supplier" className="block text-xs font-medium text-stone-700">
                  Supplier *
                </label>
                <select
                  id="new-po-supplier"
                  value={newSupplierId}
                  onChange={(event) => setNewSupplierId(event.target.value)}
                  className="mt-1 min-h-10 w-full rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm"
                >
                  {activeSuppliers.map((sup) => (
                    <option key={sup.id} value={sup.id}>
                      {sup.code} — {sup.name}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label htmlFor="new-po-notes" className="block text-xs font-medium text-stone-700">
                  Order Notes
                </label>
                <input
                  id="new-po-notes"
                  value={newPoNotes}
                  onChange={(event) => setNewPoNotes(event.target.value)}
                  placeholder="Optional delivery instructions"
                  className="mt-1 min-h-10 w-full rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm"
                />
              </div>
            </div>

            <div className="space-y-2">
              {newLines.map((line, index) => (
                <div key={index} className="grid gap-3 sm:grid-cols-12">
                  <div className="sm:col-span-6">
                    <label
                      htmlFor={`po-line-prod-${index}`}
                      className="block text-xs font-medium text-stone-700"
                    >
                      Product
                    </label>
                    <select
                      id={`po-line-prod-${index}`}
                      value={line.productId}
                      onChange={(event) =>
                        setNewLines((prev) =>
                          prev.map((row, idx) =>
                            idx === index ? { ...row, productId: event.target.value } : row,
                          ),
                        )
                      }
                      className="mt-1 min-h-10 w-full rounded-lg border border-stone-300 bg-white px-2.5 py-1.5 text-sm"
                    >
                      {productOptionsForNewPo.map((opt) => (
                        <option key={opt.id} value={opt.id}>
                          {opt.label}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="sm:col-span-3">
                    <label
                      htmlFor={`po-line-qty-${index}`}
                      className="block text-xs font-medium text-stone-700"
                    >
                      Ordered Qty *
                    </label>
                    <input
                      id={`po-line-qty-${index}`}
                      type="number"
                      step="0.001"
                      min="0.001"
                      required
                      value={line.orderedQty}
                      onChange={(event) =>
                        setNewLines((prev) =>
                          prev.map((row, idx) =>
                            idx === index ? { ...row, orderedQty: event.target.value } : row,
                          ),
                        )
                      }
                      className="mt-1 min-h-10 w-full rounded-lg border border-stone-300 bg-white px-2.5 py-1.5 text-sm font-mono"
                    />
                  </div>
                  <div className="sm:col-span-3">
                    <label
                      htmlFor={`po-line-cost-${index}`}
                      className="block text-xs font-medium text-stone-700"
                    >
                      Cost Override €
                    </label>
                    <input
                      id={`po-line-cost-${index}`}
                      type="number"
                      step="0.01"
                      min="0"
                      value={line.unitCostOverride}
                      onChange={(event) =>
                        setNewLines((prev) =>
                          prev.map((row, idx) =>
                            idx === index ? { ...row, unitCostOverride: event.target.value } : row,
                          ),
                        )
                      }
                      placeholder="Snapshot default"
                      className="mt-1 min-h-10 w-full rounded-lg border border-stone-300 bg-white px-2.5 py-1.5 text-sm font-mono"
                    />
                  </div>
                </div>
              ))}
            </div>

            <div className="flex flex-wrap gap-2">
              <Button
                type="button"
                variant="ghost"
                onClick={() =>
                  setNewLines((prev) => [
                    ...prev,
                    {
                      productId: products[0]?.id ?? "",
                      orderedQty: "5",
                      unitCostOverride: "",
                    },
                  ])
                }
              >
                Add Line
              </Button>
              <Button type="submit" disabled={isBusy || products.length === 0}>
                {isBusy ? "Saving Draft..." : "Save Draft PO"}
              </Button>
            </div>
          </form>
        </Card>
      ) : null}

      <div className="grid gap-6 lg:grid-cols-12">
        <div className="lg:col-span-5">
          <div className="overflow-hidden rounded-xl border border-stone-200 bg-white">
            <table className="w-full border-collapse text-left text-sm">
              <thead className="bg-stone-50 text-xs font-semibold uppercase tracking-wide text-stone-600">
                <tr>
                  <th className="px-4 py-3">Purchase Order</th>
                  <th className="px-3 py-3 text-right">Accepted / Ord</th>
                  <th className="px-3 py-3 text-right">Total Excl. VAT</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-stone-200">
                {isLoadingList ? (
                  <tr>
                    <td colSpan={3} className="px-4 py-8 text-center text-stone-500">
                      Loading purchase orders...
                    </td>
                  </tr>
                ) : orders.length === 0 ? (
                  <tr>
                    <td colSpan={3} className="px-4 py-8 text-center text-stone-500">
                      No purchase orders found ({totalOrders} total).
                    </td>
                  </tr>
                ) : (
                  orders.map((order) => {
                    const selected = order.id === selectedPoId;
                    return (
                      <tr
                        key={order.id}
                        className={selected ? "bg-brand-50/60" : "hover:bg-stone-50/70"}
                      >
                        <td className="px-4 py-3">
                          <button
                            type="button"
                            onClick={() => onSelectPoId(order.id)}
                            className="text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
                          >
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="font-mono font-semibold text-stone-900">
                                {order.po_number}
                              </span>
                              <StatusPill status={order.status} />
                            </div>
                            <div className="mt-0.5 text-xs text-stone-600">
                              {order.supplier_name} ({order.supplier_code})
                            </div>
                          </button>
                        </td>
                        <td className="px-3 py-3 text-right font-mono text-xs text-stone-700">
                          {order.total_accepted_qty} / {order.total_ordered_qty}
                        </td>
                        <td className="px-3 py-3 text-right font-mono font-semibold text-stone-900">
                          {formatEur(order.total_ordered_cost_excl_vat)}
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        </div>

        <div className="lg:col-span-7">
          {!selectedPoId ? (
            <Card className="p-6 text-sm text-stone-600">
              Select a purchase order on the left to review line cost snapshots, submit a draft,
              record goods receipts, or close short deliveries.
            </Card>
          ) : isLoadingDetail || !selectedPoDetail ? (
            <Card className="p-6 text-sm text-stone-500">Loading purchase order dossier...</Card>
          ) : (
            <PurchaseOrderDetailPanel
              po={selectedPoDetail}
              onPoUpdated={handlePoUpdated}
              onSessionExpired={onSessionExpired}
            />
          )}
        </div>
      </div>
    </div>
  );
}
