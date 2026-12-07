"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  formatEur,
  parsePurchasingBffError,
  type AdminCatalogueProductOption,
} from "@/components/admin/purchasing/purchasing-helpers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type {
  PurchaseOrderDetailResponse,
  SupplierDetailResponse,
  SupplierListResponse,
  SupplierSummaryResponse,
} from "@/lib/purchasing/types";

export interface SuppliersPanelProps {
  products: AdminCatalogueProductOption[];
  suppliers: SupplierSummaryResponse[];
  isLoadingSuppliers: boolean;
  onRefreshSuppliers: () => Promise<void>;
  onDraftPoFromLowStock: (supplierId: string) => Promise<void>;
  onSessionExpired: () => void;
}

export function SuppliersPanel({
  products,
  suppliers,
  isLoadingSuppliers,
  onRefreshSuppliers,
  onDraftPoFromLowStock,
  onSessionExpired,
}: SuppliersPanelProps) {
  const [searchQuery, setSearchQuery] = useState("");
  const [activeOnly, setActiveOnly] = useState(false);

  const [selectedSupplierId, setSelectedSupplierId] = useState<string | null>(null);
  const [supplierDetail, setSupplierDetail] = useState<SupplierDetailResponse | null>(null);
  const [isLoadingDetail, setIsLoadingDetail] = useState(false);

  const [showCreateForm, setShowCreateForm] = useState(false);
  const [code, setCode] = useState("");
  const [name, setName] = useState("");
  const [contactName, setContactName] = useState("");
  const [email, setEmail] = useState("");
  const [phone, setPhone] = useState("");
  const [leadTimeDays, setLeadTimeDays] = useState("2");
  const [notes, setNotes] = useState("");
  const [isSavingSupplier, setIsSavingSupplier] = useState(false);

  // Mapping form state
  const [mapProductId, setMapProductId] = useState("");
  const [mapSupplierSku, setMapSupplierSku] = useState("");
  const [mapUnitCost, setMapUnitCost] = useState("");
  const [mapMinOrderQty, setMapMinOrderQty] = useState("1");
  const [mapCaseSize, setMapCaseSize] = useState("");
  const [mapPreferred, setMapPreferred] = useState(true);
  const [isSavingMapping, setIsSavingMapping] = useState(false);

  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);

  const loadSupplierDetail = useCallback(
    async (supplierId: string) => {
      setIsLoadingDetail(true);
      setErrorMessage(null);
      try {
        const response = await fetch(`/api/admin/purchasing/suppliers/${supplierId}`, {
          method: "GET",
          credentials: "same-origin",
        });
        if (response.status === 401) {
          onSessionExpired();
          return;
        }
        if (!response.ok) {
          setErrorMessage(
            await parsePurchasingBffError(response, "Unable to load supplier details."),
          );
          return;
        }
        const data = (await response.json()) as SupplierDetailResponse;
        setSupplierDetail(data);
      } catch {
        setErrorMessage("Network error while loading supplier details.");
      } finally {
        setIsLoadingDetail(false);
      }
    },
    [onSessionExpired],
  );

  useEffect(() => {
    if (selectedSupplierId) {
      void loadSupplierDetail(selectedSupplierId);
    } else {
      setSupplierDetail(null);
    }
  }, [loadSupplierDetail, selectedSupplierId]);

  useEffect(() => {
    if (!mapProductId && products.length > 0 && products[0]) {
      setMapProductId(products[0].id);
    }
  }, [mapProductId, products]);

  async function handleCreateSupplier(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setErrorMessage(null);
    setStatusMessage(null);
    setIsSavingSupplier(true);
    try {
      const response = await fetch("/api/admin/purchasing/suppliers", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          code: code.trim(),
          name: name.trim(),
          contact_name: contactName.trim() || null,
          email: email.trim() || null,
          phone: phone.trim() || null,
          lead_time_days: Number.parseInt(leadTimeDays, 10) || 2,
          is_active: true,
          notes: notes.trim() || null,
        }),
      });
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        setErrorMessage(await parsePurchasingBffError(response, "Unable to create supplier."));
        return;
      }
      const created = (await response.json()) as SupplierDetailResponse;
      setShowCreateForm(false);
      setCode("");
      setName("");
      setContactName("");
      setEmail("");
      setPhone("");
      setLeadTimeDays("2");
      setNotes("");
      setStatusMessage(`Created supplier ${created.code} (${created.name}).`);
      setSelectedSupplierId(created.id);
      setSupplierDetail(created);
      await onRefreshSuppliers();
    } catch {
      setErrorMessage("Network error while creating supplier.");
    } finally {
      setIsSavingSupplier(false);
    }
  }

  async function handleToggleSupplierActive(supplier: SupplierDetailResponse) {
    setErrorMessage(null);
    setStatusMessage(null);
    setIsSavingSupplier(true);
    try {
      const response = await fetch(`/api/admin/purchasing/suppliers/${supplier.id}`, {
        method: "PATCH",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ is_active: !supplier.is_active }),
      });
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        setErrorMessage(await parsePurchasingBffError(response, "Unable to update supplier."));
        return;
      }
      const updated = (await response.json()) as SupplierDetailResponse;
      setSupplierDetail(updated);
      setStatusMessage(
        `${updated.name} marked ${updated.is_active ? "Active" : "Inactive"}.`,
      );
      await onRefreshSuppliers();
    } catch {
      setErrorMessage("Network error while updating supplier status.");
    } finally {
      setIsSavingSupplier(false);
    }
  }

  async function handleSaveProductMapping(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!supplierDetail || !mapProductId) {
      return;
    }
    setErrorMessage(null);
    setStatusMessage(null);
    setIsSavingMapping(true);
    try {
      const response = await fetch(`/api/admin/purchasing/suppliers/${supplierDetail.id}/products`, {
        method: "PUT",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          product_id: mapProductId,
          supplier_sku: mapSupplierSku.trim() || null,
          unit_cost_excl_vat: mapUnitCost.trim(),
          min_order_qty: mapMinOrderQty.trim() || "1",
          case_size: mapCaseSize.trim() || null,
          is_preferred: mapPreferred,
          is_active: true,
        }),
      });
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        setErrorMessage(
          await parsePurchasingBffError(response, "Unable to save supplier product cost."),
        );
        return;
      }
      const updated = (await response.json()) as SupplierDetailResponse;
      setSupplierDetail(updated);
      setMapSupplierSku("");
      setMapUnitCost("");
      setMapMinOrderQty("1");
      setMapCaseSize("");
      setStatusMessage(`Saved product sourcing terms for ${updated.name}.`);
      await onRefreshSuppliers();
    } catch {
      setErrorMessage("Network error while saving supplier product terms.");
    } finally {
      setIsSavingMapping(false);
    }
  }

  async function handleRemoveMapping(supplierId: string, productId: string, sku: string) {
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const response = await fetch(
        `/api/admin/purchasing/suppliers/${supplierId}/products/${productId}`,
        {
          method: "DELETE",
          credentials: "same-origin",
        },
      );
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        setErrorMessage(
          await parsePurchasingBffError(response, "Unable to remove product mapping."),
        );
        return;
      }
      const updated = (await response.json()) as SupplierDetailResponse;
      setSupplierDetail(updated);
      setStatusMessage(`Removed ${sku} from ${updated.name}.`);
      await onRefreshSuppliers();
    } catch {
      setErrorMessage("Network error while removing supplier product mapping.");
    }
  }

  const filteredSuppliers = suppliers.filter((s) => {
    if (activeOnly && !s.is_active) {
      return false;
    }
    const q = searchQuery.trim().toLowerCase();
    if (!q) {
      return true;
    }
    return (
      s.code.toLowerCase().includes(q) ||
      s.name.toLowerCase().includes(q) ||
      (s.contact_name?.toLowerCase().includes(q) ?? false)
    );
  });

  // Unused import guard note: SupplierListResponse & PurchaseOrderDetailResponse imported for clarity cleanly via parent
  void (0 as unknown as SupplierListResponse | PurchaseOrderDetailResponse | undefined);

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <div>
            <label htmlFor="supplier-search" className="block text-xs font-medium text-stone-700">
              Search suppliers
            </label>
            <input
              id="supplier-search"
              type="search"
              value={searchQuery}
              onChange={(event) => setSearchQuery(event.target.value)}
              placeholder="Search code, supplier name, or contact..."
              className="mt-1 min-h-10 w-64 rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
            />
          </div>
          <label className="mt-5 inline-flex items-center gap-2 text-sm text-stone-700">
            <input
              type="checkbox"
              checked={activeOnly}
              onChange={(event) => setActiveOnly(event.target.checked)}
              className="h-4 w-4 rounded border-stone-300 text-brand-600 focus:ring-brand-600"
            />
            Active only
          </label>
        </div>

        <Button
          type="button"
          variant={showCreateForm ? "secondary" : "primary"}
          onClick={() => setShowCreateForm((prev) => !prev)}
        >
          {showCreateForm ? "Close Supplier Form" : "New Supplier"}
        </Button>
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

      {showCreateForm ? (
        <Card className="border-stone-200 bg-stone-50/70 p-5">
          <h2 className="text-base font-semibold text-stone-900">Add Grocery Supplier</h2>
          <form onSubmit={handleCreateSupplier} className="mt-4 grid gap-4 sm:grid-cols-3">
            <div>
              <label htmlFor="new-sup-code" className="block text-xs font-medium text-stone-700">
                Supplier Code *
              </label>
              <input
                id="new-sup-code"
                required
                value={code}
                onChange={(event) => setCode(event.target.value)}
                placeholder="e.g. SUP-DAIRY"
                className="mt-1 min-h-10 w-full rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm uppercase"
              />
            </div>
            <div>
              <label htmlFor="new-sup-name" className="block text-xs font-medium text-stone-700">
                Supplier Name *
              </label>
              <input
                id="new-sup-name"
                required
                value={name}
                onChange={(event) => setName(event.target.value)}
                placeholder="Emerald Valley Foods"
                className="mt-1 min-h-10 w-full rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm"
              />
            </div>
            <div>
              <label htmlFor="new-sup-lead" className="block text-xs font-medium text-stone-700">
                Lead Time (Days)
              </label>
              <input
                id="new-sup-lead"
                type="number"
                min="0"
                max="365"
                value={leadTimeDays}
                onChange={(event) => setLeadTimeDays(event.target.value)}
                className="mt-1 min-h-10 w-full rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm"
              />
            </div>
            <div>
              <label htmlFor="new-sup-contact" className="block text-xs font-medium text-stone-700">
                Contact Name
              </label>
              <input
                id="new-sup-contact"
                value={contactName}
                onChange={(event) => setContactName(event.target.value)}
                className="mt-1 min-h-10 w-full rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm"
              />
            </div>
            <div>
              <label htmlFor="new-sup-email" className="block text-xs font-medium text-stone-700">
                Contact Email
              </label>
              <input
                id="new-sup-email"
                type="email"
                value={email}
                onChange={(event) => setEmail(event.target.value)}
                className="mt-1 min-h-10 w-full rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm"
              />
            </div>
            <div>
              <label htmlFor="new-sup-phone" className="block text-xs font-medium text-stone-700">
                Phone
              </label>
              <input
                id="new-sup-phone"
                value={phone}
                onChange={(event) => setPhone(event.target.value)}
                className="mt-1 min-h-10 w-full rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm"
              />
            </div>
            <div className="sm:col-span-3">
              <label htmlFor="new-sup-notes" className="block text-xs font-medium text-stone-700">
                Notes
              </label>
              <input
                id="new-sup-notes"
                value={notes}
                onChange={(event) => setNotes(event.target.value)}
                placeholder="Delivery window or ordering cut-off notes"
                className="mt-1 min-h-10 w-full rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm"
              />
            </div>
            <div className="flex gap-2 sm:col-span-3">
              <Button type="submit" disabled={isSavingSupplier}>
                {isSavingSupplier ? "Saving..." : "Create Supplier"}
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
                  <th scope="col" className="px-4 py-3">
                    Supplier
                  </th>
                  <th scope="col" className="px-3 py-3 text-right">
                    SKUs
                  </th>
                  <th scope="col" className="px-3 py-3 text-right">
                    Open POs
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-stone-200">
                {isLoadingSuppliers ? (
                  <tr>
                    <td colSpan={3} className="px-4 py-8 text-center text-stone-500">
                      Loading suppliers...
                    </td>
                  </tr>
                ) : filteredSuppliers.length === 0 ? (
                  <tr>
                    <td colSpan={3} className="px-4 py-8 text-center text-stone-500">
                      No suppliers recorded yet. Create a supplier to map products and costs.
                    </td>
                  </tr>
                ) : (
                  filteredSuppliers.map((sup) => {
                    const selected = sup.id === selectedSupplierId;
                    return (
                      <tr
                        key={sup.id}
                        className={selected ? "bg-brand-50/60" : "hover:bg-stone-50/70"}
                      >
                        <td className="px-4 py-3">
                          <button
                            type="button"
                            onClick={() => setSelectedSupplierId(sup.id)}
                            className="text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
                          >
                            <div className="font-semibold text-stone-900">{sup.name}</div>
                            <div className="mt-0.5 flex items-center gap-2 text-xs text-stone-500">
                              <span className="font-mono">{sup.code}</span>
                              <span>·</span>
                              <span>{sup.lead_time_days}d lead</span>
                              {!sup.is_active ? <Badge tone="neutral">Inactive</Badge> : null}
                            </div>
                          </button>
                        </td>
                        <td className="px-3 py-3 text-right font-mono text-stone-700">
                          {sup.mapped_product_count}
                        </td>
                        <td className="px-3 py-3 text-right font-mono text-stone-700">
                          {sup.open_po_count}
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
          {!selectedSupplierId ? (
            <Card className="p-6 text-sm text-stone-600">
              Select a supplier on the left to inspect its mapped SKUs, manage unit cost terms, or
              generate a draft purchase order from low-stock items.
            </Card>
          ) : isLoadingDetail || !supplierDetail ? (
            <Card className="p-6 text-sm text-stone-500">Loading supplier catalog...</Card>
          ) : (
            <Card className="space-y-5 p-5">
              <div className="flex flex-wrap items-start justify-between gap-3 border-b border-stone-200 pb-4">
                <div>
                  <div className="flex items-center gap-2">
                    <h2 className="text-lg font-bold text-stone-900">{supplierDetail.name}</h2>
                    <Badge tone={supplierDetail.is_active ? "brand" : "neutral"}>
                      {supplierDetail.is_active ? "Active" : "Inactive"}
                    </Badge>
                  </div>
                  <p className="mt-1 text-xs text-stone-600">
                    Code: <span className="font-mono font-semibold">{supplierDetail.code}</span> ·
                    Lead time: {supplierDetail.lead_time_days} day(s)
                    {supplierDetail.contact_name ? ` · ${supplierDetail.contact_name}` : ""}
                    {supplierDetail.email ? ` · ${supplierDetail.email}` : ""}
                  </p>
                </div>
                <div className="flex flex-wrap gap-2">
                  <Button
                    type="button"
                    variant="secondary"
                    disabled={!supplierDetail.is_active}
                    onClick={() => void onDraftPoFromLowStock(supplierDetail.id)}
                  >
                    Draft Low-Stock PO
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    disabled={isSavingSupplier}
                    onClick={() => void handleToggleSupplierActive(supplierDetail)}
                  >
                    {supplierDetail.is_active ? "Deactivate" : "Reactivate"}
                  </Button>
                </div>
              </div>

              <form
                onSubmit={handleSaveProductMapping}
                className="grid gap-3 rounded-xl border border-stone-200 bg-stone-50/70 p-4 sm:grid-cols-4"
              >
                <div className="sm:col-span-2">
                  <label
                    htmlFor="map-product-select"
                    className="block text-xs font-medium text-stone-700"
                  >
                    Catalogue Product
                  </label>
                  <select
                    id="map-product-select"
                    value={mapProductId}
                    onChange={(event) => setMapProductId(event.target.value)}
                    className="mt-1 min-h-10 w-full rounded-lg border border-stone-300 bg-white px-2.5 py-1.5 text-sm"
                  >
                    {products.map((prod) => (
                      <option key={prod.id} value={prod.id}>
                        {prod.sku} — {prod.name} ({prod.pricing_unit})
                      </option>
                    ))}
                  </select>
                </div>

                <div>
                  <label htmlFor="map-unit-cost" className="block text-xs font-medium text-stone-700">
                    Cost € Excl. VAT *
                  </label>
                  <input
                    id="map-unit-cost"
                    type="number"
                    step="0.01"
                    min="0"
                    required
                    value={mapUnitCost}
                    onChange={(event) => setMapUnitCost(event.target.value)}
                    placeholder="1.45"
                    className="mt-1 min-h-10 w-full rounded-lg border border-stone-300 bg-white px-2.5 py-1.5 text-sm font-mono"
                  />
                </div>

                <div>
                  <label htmlFor="map-sup-sku" className="block text-xs font-medium text-stone-700">
                    Supplier SKU
                  </label>
                  <input
                    id="map-sup-sku"
                    value={mapSupplierSku}
                    onChange={(event) => setMapSupplierSku(event.target.value)}
                    placeholder="Optional"
                    className="mt-1 min-h-10 w-full rounded-lg border border-stone-300 bg-white px-2.5 py-1.5 text-sm font-mono"
                  />
                </div>

                <div>
                  <label htmlFor="map-moq" className="block text-xs font-medium text-stone-700">
                    Min Order Qty
                  </label>
                  <input
                    id="map-moq"
                    type="number"
                    step="0.001"
                    min="0.001"
                    value={mapMinOrderQty}
                    onChange={(event) => setMapMinOrderQty(event.target.value)}
                    className="mt-1 min-h-10 w-full rounded-lg border border-stone-300 bg-white px-2.5 py-1.5 text-sm font-mono"
                  />
                </div>

                <div>
                  <label htmlFor="map-case-size" className="block text-xs font-medium text-stone-700">
                    Case Size
                  </label>
                  <input
                    id="map-case-size"
                    type="number"
                    step="0.001"
                    min="0.001"
                    value={mapCaseSize}
                    onChange={(event) => setMapCaseSize(event.target.value)}
                    placeholder="Optional"
                    className="mt-1 min-h-10 w-full rounded-lg border border-stone-300 bg-white px-2.5 py-1.5 text-sm font-mono"
                  />
                </div>

                <label className="mt-5 inline-flex items-center gap-2 text-sm text-stone-700">
                  <input
                    type="checkbox"
                    checked={mapPreferred}
                    onChange={(event) => setMapPreferred(event.target.checked)}
                    className="h-4 w-4 rounded border-stone-300 text-brand-600 focus:ring-brand-600"
                  />
                  Preferred
                </label>

                <div className="flex items-end">
                  <Button type="submit" disabled={isSavingMapping || products.length === 0}>
                    {isSavingMapping ? "Saving..." : "Save Product Cost"}
                  </Button>
                </div>
              </form>

              <div className="overflow-x-auto rounded-xl border border-stone-200">
                <table className="w-full border-collapse text-left text-sm">
                  <thead className="bg-stone-50 text-xs font-semibold uppercase tracking-wide text-stone-600">
                    <tr>
                      <th scope="col" className="px-3 py-2.5">
                        Product
                      </th>
                      <th scope="col" className="px-3 py-2.5 text-right">
                        Cost Excl. VAT
                      </th>
                      <th scope="col" className="px-3 py-2.5 text-right">
                        MOQ
                      </th>
                      <th scope="col" className="px-3 py-2.5 text-right">
                        Stock / Thresh
                      </th>
                      <th scope="col" className="px-3 py-2.5 text-right">
                        Action
                      </th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-stone-200">
                    {supplierDetail.products.length === 0 ? (
                      <tr>
                        <td colSpan={5} className="px-3 py-6 text-center text-stone-500">
                          No catalogue products mapped to this supplier yet.
                        </td>
                      </tr>
                    ) : (
                      supplierDetail.products.map((item) => (
                        <tr key={item.id}>
                          <td className="px-3 py-2.5">
                            <div className="font-semibold text-stone-900">{item.product_name}</div>
                            <div className="text-xs text-stone-500 font-mono">
                              {item.sku}
                              {item.supplier_sku ? ` · Sup: ${item.supplier_sku}` : ""}
                            </div>
                          </td>
                          <td className="px-3 py-2.5 text-right font-mono font-semibold text-stone-900">
                            {formatEur(item.unit_cost_excl_vat)}
                          </td>
                          <td className="px-3 py-2.5 text-right font-mono text-stone-700">
                            {item.min_order_qty}
                          </td>
                          <td className="px-3 py-2.5 text-right font-mono text-xs text-stone-700">
                            {item.available_qty} / {item.low_stock_threshold}
                          </td>
                          <td className="px-3 py-2.5 text-right">
                            <Button
                              type="button"
                              variant="ghost"
                              onClick={() =>
                                void handleRemoveMapping(
                                  supplierDetail.id,
                                  item.product_id,
                                  item.sku,
                                )
                              }
                            >
                              Remove
                            </Button>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </Card>
          )}
        </div>
      </div>
    </div>
  );
}
