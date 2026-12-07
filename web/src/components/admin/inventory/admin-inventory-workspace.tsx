"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { AdminPortalHeader } from "@/components/admin/admin-session-gate";
import { AdjustStockModal } from "@/components/admin/inventory/adjust-stock-modal";
import { BulkCsvImportModal } from "@/components/admin/inventory/bulk-csv-import-modal";
import {
  downloadInventoryCsvExport,
  InventoryStatusBadge,
  parseBffError,
} from "@/components/admin/inventory/inventory-helpers";
import { MovementHistoryModal } from "@/components/admin/inventory/movement-history-modal";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { isManagerRole, type AuthenticatedUser } from "@/lib/auth/roles";
import type {
  BulkInventoryImportResponse,
  InventoryAdjustmentResponse,
  InventoryItem,
  InventoryListResponse,
} from "@/lib/inventory/types";

const PAGE_SIZE = 20;

export interface AdminInventoryWorkspaceProps {
  user: AuthenticatedUser;
}

export function AdminInventoryWorkspace({ user }: AdminInventoryWorkspaceProps) {
  const router = useRouter();
  const routerRef = useRef(router);
  routerRef.current = router;

  const [searchInput, setSearchInput] = useState("");
  const [appliedSearch, setAppliedSearch] = useState("");
  const [lowStockOnly, setLowStockOnly] = useState(false);
  const [outOfStockOnly, setOutOfStockOnly] = useState(false);
  const [offset, setOffset] = useState(0);

  const [items, setItems] = useState<InventoryItem[]>([]);
  const [total, setTotal] = useState(0);
  const [isLoading, setIsLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [statusNotice, setStatusNotice] = useState<string | null>(null);
  const [lastImportBatch, setLastImportBatch] = useState<BulkInventoryImportResponse | null>(
    null,
  );

  const [adjustingItem, setAdjustingItem] = useState<InventoryItem | null>(null);
  const [historyItem, setHistoryItem] = useState<InventoryItem | null>(null);
  const [isBulkOpen, setIsBulkOpen] = useState(false);
  const [isExporting, setIsExporting] = useState(false);

  const handleSessionExpired = useCallback(() => {
    routerRef.current.replace("/admin/login?reason=session_expired");
  }, []);

  const fetchInventory = useCallback(async () => {
    setIsLoading(true);
    setLoadError(null);
    try {
      const params = new URLSearchParams({
        limit: String(PAGE_SIZE),
        offset: String(offset),
      });
      if (appliedSearch) {
        params.set("q", appliedSearch);
      }
      if (lowStockOnly) {
        params.set("low_stock_only", "true");
      }
      if (outOfStockOnly) {
        params.set("out_of_stock_only", "true");
      }

      const response = await fetch(`/api/admin/inventory?${params.toString()}`, {
        method: "GET",
        credentials: "same-origin",
      });

      if (response.status === 401) {
        handleSessionExpired();
        return;
      }

      if (!response.ok) {
        const parsed = await parseBffError(response, "Unable to load store inventory.");
        setLoadError(parsed.message);
        return;
      }

      const data = (await response.json()) as InventoryListResponse;
      setItems(data.items);
      setTotal(data.total);
    } catch {
      setLoadError("Network error while loading store inventory. Please retry.");
    } finally {
      setIsLoading(false);
    }
  }, [appliedSearch, handleSessionExpired, lowStockOnly, offset, outOfStockOnly]);

  useEffect(() => {
    void fetchInventory();
  }, [fetchInventory]);

  function handleSearchSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setOffset(0);
    setAppliedSearch(searchInput.trim());
  }

  function handleAdjustmentSuccess(result: InventoryAdjustmentResponse) {
    setAdjustingItem(null);
    setStatusNotice(
      result.movement
        ? `Updated ${result.item.sku}: on-hand is now ${result.item.on_hand_qty} (${result.movement.reason}).`
        : `Updated low-stock threshold for ${result.item.sku} to ${result.item.low_stock_threshold}.`,
    );
    void fetchInventory();
  }

  function handleBulkImportSuccess(result: BulkInventoryImportResponse) {
    setIsBulkOpen(false);
    setLastImportBatch(result);
    setStatusNotice(
      `Imported stock-take batch ${result.batch_id.slice(0, 8)}: ${result.processed_count} SKUs processed, ${result.adjusted_count} adjusted, ${result.skipped_count} skipped.`,
    );
    void fetchInventory();
  }

  function handleClearFilters() {
    setSearchInput("");
    setAppliedSearch("");
    setLowStockOnly(false);
    setOutOfStockOnly(false);
    setOffset(0);
  }

  const canManageInventory = isManagerRole(user.role);
  const hasActiveFilters = Boolean(appliedSearch) || lowStockOnly || outOfStockOnly;
  const exportParams = new URLSearchParams();
  if (appliedSearch) {
    exportParams.set("q", appliedSearch);
  }
  if (lowStockOnly) {
    exportParams.set("low_stock_only", "true");
  }
  if (outOfStockOnly) {
    exportParams.set("out_of_stock_only", "true");
  }
  const exportQuery = exportParams.toString();
  const exportHref = `/api/admin/inventory/export${exportQuery ? `?${exportQuery}` : ""}`;

  async function handleExportCsv() {
    setLoadError(null);
    setIsExporting(true);
    try {
      const outcome = await downloadInventoryCsvExport(exportHref);
      if (!outcome.ok) {
        if (outcome.sessionExpired) {
          handleSessionExpired();
          return;
        }
        setLoadError(
          outcome.details.length > 0
            ? `${outcome.message} (${outcome.details.join("; ")})`
            : outcome.message,
        );
      }
    } finally {
      setIsExporting(false);
    }
  }
  const lowStockInView = items.filter((item) => item.low_stock).length;
  const outOfStockInView = items.filter((item) => !item.in_stock).length;
  const hasPrev = offset > 0;
  const hasNext = offset + items.length < total;
  const startIndex = total === 0 ? 0 : offset + 1;
  const endIndex = offset + items.length;

  return (
    <div className="space-y-6">
      <Card className="p-6 sm:p-8">
        <AdminPortalHeader
          user={user}
          showLogout={false}
          title={
            canManageInventory
              ? "Inventory & Stock-Take Control"
              : "Inventory Availability (Read-Only)"
          }
          subtitle={
            canManageInventory
              ? "Monitor on-hand vs. reserved quantities, record restocks or write-offs, review movement history, and run atomic CSV stock-takes."
              : "Check live on-hand, reserved, and available stock balances across store SKUs."
          }
        />

        {!canManageInventory ? (
          <div
            role="status"
            className="mt-5 rounded-xl border border-stone-200 bg-stone-50 px-4 py-3 text-sm text-stone-700"
          >
            <span className="font-semibold text-stone-900">Read-only view:</span> Picker
            Staff can search and verify live stock availability. Stock adjustments, movement
            ledgers, and CSV stock-take imports are restricted to Store Manager and System
            Admin.
          </div>
        ) : null}

        <div className="mt-5 flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <Badge tone="neutral">{total} matching SKUs</Badge>
            <Badge tone="amber">{lowStockInView} low stock in view</Badge>
            {outOfStockInView > 0 ? (
              <Badge className="border-red-200 bg-red-50 text-red-900">
                {outOfStockInView} out of stock in view
              </Badge>
            ) : null}
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            <Link
              href="/admin"
              className="inline-flex min-h-11 items-center justify-center rounded-lg border border-stone-300 bg-white px-4 py-2 text-sm font-semibold text-stone-900 hover:bg-stone-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
            >
              Admin Home
            </Link>
            {canManageInventory ? (
              <>
                <Button
                  type="button"
                  variant="secondary"
                  disabled={isExporting}
                  onClick={() => void handleExportCsv()}
                >
                  {isExporting ? "Exporting..." : "Export Stock-Take CSV"}
                </Button>
                <Button type="button" variant="primary" onClick={() => setIsBulkOpen(true)}>
                  Bulk CSV Stock-Take
                </Button>
              </>
            ) : null}
          </div>
        </div>

        <form
          onSubmit={handleSearchSubmit}
          className="mt-6 flex flex-wrap items-center gap-3 rounded-xl border border-stone-200 bg-stone-50/70 p-3.5"
        >
          <div className="min-w-[220px] flex-1">
            <label htmlFor="inventory-search" className="sr-only">
              Search inventory by SKU, product name, or barcode
            </label>
            <input
              id="inventory-search"
              type="search"
              placeholder="Search by SKU, product name, or barcode..."
              value={searchInput}
              onChange={(event) => setSearchInput(event.target.value)}
              className="block min-h-11 w-full rounded-lg border border-stone-300 bg-white px-3.5 py-2 text-sm text-stone-900 placeholder:text-stone-400 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
            />
          </div>

          <label className="flex min-h-11 cursor-pointer items-center gap-2 rounded-lg border border-stone-200 bg-white px-3 py-2 text-sm text-stone-800">
            <input
              type="checkbox"
              checked={lowStockOnly}
              onChange={(event) => {
                setLowStockOnly(event.target.checked);
                setOffset(0);
              }}
              className="h-4 w-4 rounded border-stone-300 text-brand-600 focus:ring-brand-600"
            />
            <span>Low stock only</span>
          </label>

          <label className="flex min-h-11 cursor-pointer items-center gap-2 rounded-lg border border-stone-200 bg-white px-3 py-2 text-sm text-stone-800">
            <input
              type="checkbox"
              checked={outOfStockOnly}
              onChange={(event) => {
                setOutOfStockOnly(event.target.checked);
                setOffset(0);
              }}
              className="h-4 w-4 rounded border-stone-300 text-brand-600 focus:ring-brand-600"
            />
            <span>Out of stock only</span>
          </label>

          <Button type="submit" variant="secondary">
            Search
          </Button>
          {hasActiveFilters ? (
            <Button type="button" variant="ghost" onClick={handleClearFilters}>
              Clear filters
            </Button>
          ) : null}
          <Button type="button" variant="ghost" onClick={() => void fetchInventory()}>
            Refresh
          </Button>
        </form>

        {statusNotice ? (
          <div
            role="status"
            aria-live="polite"
            className="mt-4 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-brand-600/25 bg-brand-50 px-4 py-2.5 text-sm text-brand-900"
          >
            <span>{statusNotice}</span>
            <button
              type="button"
              onClick={() => setStatusNotice(null)}
              className="text-xs font-semibold underline hover:no-underline"
            >
              Dismiss
            </button>
          </div>
        ) : null}

        {lastImportBatch && lastImportBatch.items.length > 0 ? (
          <div className="mt-4 rounded-xl border border-stone-200 bg-stone-50 px-4 py-3 text-xs text-stone-700">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="font-semibold text-stone-900">
                Last Batch #{lastImportBatch.batch_id.slice(0, 8)} ·{" "}
                {lastImportBatch.adjusted_count} adjusted · {lastImportBatch.skipped_count} skipped
              </p>
              <button
                type="button"
                onClick={() => setLastImportBatch(null)}
                className="font-semibold underline hover:no-underline"
              >
                Hide summary
              </button>
            </div>
            <div className="mt-2 flex flex-wrap gap-2">
              {lastImportBatch.items.slice(0, 12).map((item) => (
                <Badge key={item.product_id} tone={item.in_stock ? "neutral" : "amber"}>
                  {item.sku}: {item.on_hand_qty} on hand ({item.available_qty} avail)
                </Badge>
              ))}
              {lastImportBatch.items.length > 12 ? (
                <span className="self-center text-stone-500">
                  +{lastImportBatch.items.length - 12} more SKUs
                </span>
              ) : null}
            </div>
          </div>
        ) : null}

        {loadError ? (
          <div
            role="alert"
            className="mt-4 rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800"
          >
            {loadError}
          </div>
        ) : null}

        <div className="mt-5 overflow-x-auto rounded-xl border border-stone-200 bg-white">
          <table className="w-full border-collapse text-left text-sm">
            <thead className="bg-stone-50 text-xs font-semibold uppercase tracking-wide text-stone-600">
              <tr>
                <th scope="col" className="px-4 py-3">
                  Product
                </th>
                <th scope="col" className="px-4 py-3">
                  SKU
                </th>
                <th scope="col" className="px-4 py-3 text-right">
                  On Hand
                </th>
                <th scope="col" className="px-4 py-3 text-right">
                  Reserved
                </th>
                <th scope="col" className="px-4 py-3 text-right">
                  Available
                </th>
                <th scope="col" className="px-4 py-3 text-right">
                  Threshold
                </th>
                <th scope="col" className="px-4 py-3">
                  Status
                </th>
                {canManageInventory ? (
                  <th scope="col" className="px-4 py-3 text-right">
                    Actions
                  </th>
                ) : null}
              </tr>
            </thead>
            <tbody className="divide-y divide-stone-200">
              {isLoading ? (
                <tr>
                  <td
                    colSpan={canManageInventory ? 8 : 7}
                    className="px-4 py-8 text-center text-stone-500"
                  >
                    Loading inventory balances...
                  </td>
                </tr>
              ) : items.length === 0 ? (
                <tr>
                  <td
                    colSpan={canManageInventory ? 8 : 7}
                    className="px-4 py-8 text-center text-stone-500"
                  >
                    No inventory items match the current filters.
                  </td>
                </tr>
              ) : (
                items.map((item) => (
                  <tr key={item.product_id} className="hover:bg-stone-50/70">
                    <td className="px-4 py-3">
                      <div className="font-semibold text-stone-900">{item.product_name}</div>
                      <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-xs text-stone-500">
                        <span>{item.unit_display_label}</span>
                        <span>·</span>
                        <span>{item.pricing_unit}</span>
                        {!item.is_active ? (
                          <Badge tone="neutral">Inactive</Badge>
                        ) : null}
                      </div>
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-stone-700">
                      <div>{item.sku}</div>
                      {item.barcode ? (
                        <div className="text-stone-400">{item.barcode}</div>
                      ) : null}
                    </td>
                    <td className="whitespace-nowrap px-4 py-3 text-right font-mono text-stone-900">
                      {item.on_hand_qty}
                    </td>
                    <td className="whitespace-nowrap px-4 py-3 text-right font-mono text-stone-600">
                      {item.reserved_qty}
                    </td>
                    <td className="whitespace-nowrap px-4 py-3 text-right font-mono font-semibold text-stone-900">
                      {item.available_qty}
                    </td>
                    <td className="whitespace-nowrap px-4 py-3 text-right font-mono text-stone-600">
                      {item.low_stock_threshold}
                    </td>
                    <td className="whitespace-nowrap px-4 py-3">
                      <InventoryStatusBadge inStock={item.in_stock} lowStock={item.low_stock} />
                    </td>
                    {canManageInventory ? (
                      <td className="whitespace-nowrap px-4 py-3 text-right">
                        <div className="inline-flex items-center gap-2">
                          <Button
                            type="button"
                            variant="secondary"
                            onClick={() => setAdjustingItem(item)}
                          >
                            Adjust
                          </Button>
                          <Button
                            type="button"
                            variant="ghost"
                            onClick={() => setHistoryItem(item)}
                          >
                            History
                          </Button>
                        </div>
                      </td>
                    ) : null}
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>

        <div className="mt-4 flex flex-wrap items-center justify-between gap-3 text-xs text-stone-600">
          <p>
            Showing {startIndex}–{endIndex} of {total} items
          </p>
          <div className="flex gap-2">
            <Button
              type="button"
              variant="secondary"
              disabled={!hasPrev || isLoading}
              onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
            >
              Previous
            </Button>
            <Button
              type="button"
              variant="secondary"
              disabled={!hasNext || isLoading}
              onClick={() => setOffset(offset + PAGE_SIZE)}
            >
              Next
            </Button>
          </div>
        </div>
      </Card>

      {canManageInventory && adjustingItem ? (
        <AdjustStockModal
          item={adjustingItem}
          onClose={() => setAdjustingItem(null)}
          onSessionExpired={handleSessionExpired}
          onSuccess={handleAdjustmentSuccess}
        />
      ) : null}

      {canManageInventory && historyItem ? (
        <MovementHistoryModal
          item={historyItem}
          onClose={() => setHistoryItem(null)}
          onSessionExpired={handleSessionExpired}
        />
      ) : null}

      {canManageInventory && isBulkOpen ? (
        <BulkCsvImportModal
          exportHref={exportHref}
          onClose={() => setIsBulkOpen(false)}
          onSessionExpired={handleSessionExpired}
          onSuccess={handleBulkImportSuccess}
        />
      ) : null}
    </div>
  );
}
