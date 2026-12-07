"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  downloadReportCsv,
  parseReportBffError,
} from "@/components/admin/reports/reports-helpers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type { LowStockReportResponse } from "@/lib/reports/types";

const PAGE_SIZE = 25;

export interface LowStockReportPanelProps {
  onSessionExpired: () => void;
}

export function LowStockReportPanel({ onSessionExpired }: LowStockReportPanelProps) {
  const [searchInput, setSearchInput] = useState("");
  const [appliedSearch, setAppliedSearch] = useState("");
  const [outOfStockOnly, setOutOfStockOnly] = useState(false);
  const [includeInactive, setIncludeInactive] = useState(false);
  const [offset, setOffset] = useState(0);

  const [report, setReport] = useState<LowStockReportResponse | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [isExporting, setIsExporting] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const loadReport = useCallback(async () => {
    setIsLoading(true);
    setErrorMessage(null);
    try {
      const params = new URLSearchParams({
        limit: String(PAGE_SIZE),
        offset: String(offset),
      });
      if (appliedSearch) {
        params.set("q", appliedSearch);
      }
      if (outOfStockOnly) {
        params.set("out_of_stock_only", "true");
      }
      if (includeInactive) {
        params.set("include_inactive", "true");
      }

      const response = await fetch(`/api/admin/reports/low-stock?${params.toString()}`, {
        method: "GET",
        credentials: "same-origin",
      });
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        setErrorMessage(await parseReportBffError(response, "Unable to load low-stock report."));
        return;
      }
      const data = (await response.json()) as LowStockReportResponse;
      setReport(data);
    } catch {
      setErrorMessage("Network error while loading low-stock report.");
    } finally {
      setIsLoading(false);
    }
  }, [appliedSearch, includeInactive, offset, onSessionExpired, outOfStockOnly]);

  useEffect(() => {
    void loadReport();
  }, [loadReport]);

  function handleSearchSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setOffset(0);
    setAppliedSearch(searchInput.trim());
  }

  function handleClearFilters() {
    setSearchInput("");
    setAppliedSearch("");
    setOutOfStockOnly(false);
    setIncludeInactive(false);
    setOffset(0);
  }

  async function handleExportCsv() {
    setErrorMessage(null);
    setIsExporting(true);
    try {
      const params = new URLSearchParams({ format: "csv" });
      if (appliedSearch) {
        params.set("q", appliedSearch);
      }
      if (outOfStockOnly) {
        params.set("out_of_stock_only", "true");
      }
      if (includeInactive) {
        params.set("include_inactive", "true");
      }
      const result = await downloadReportCsv(
        `/api/admin/reports/low-stock?${params.toString()}`,
        "low-stock-report.csv",
      );
      if (!result.ok) {
        if (result.sessionExpired) {
          onSessionExpired();
          return;
        }
        setErrorMessage(result.message);
      }
    } finally {
      setIsExporting(false);
    }
  }

  const items = report?.items ?? [];
  const summary = report?.summary;
  const total = report?.total ?? 0;
  const hasActiveFilters = Boolean(appliedSearch) || outOfStockOnly || includeInactive;
  const hasPrev = offset > 0;
  const hasNext = offset + items.length < total;
  const startIndex = total === 0 ? 0 : offset + 1;
  const endIndex = offset + items.length;

  return (
    <div className="space-y-5">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Card className="p-4">
          <p className="text-xs font-medium text-stone-500">Total Low Stock</p>
          <p className="mt-1 text-2xl font-bold text-stone-900">
            {summary?.total_low_stock ?? "—"}
          </p>
        </Card>
        <Card className="p-4">
          <p className="text-xs font-medium text-stone-500">Active SKUs Low</p>
          <p className="mt-1 text-2xl font-bold text-amber-800">
            {summary?.active_low_stock_count ?? "—"}
          </p>
        </Card>
        <Card className="p-4">
          <p className="text-xs font-medium text-stone-500">Out of Stock</p>
          <p className="mt-1 text-2xl font-bold text-red-700">
            {summary?.out_of_stock_count ?? "—"}
          </p>
        </Card>
        <Card className="p-4">
          <p className="text-xs font-medium text-stone-500">Inactive Low Stock</p>
          <p className="mt-1 text-2xl font-bold text-stone-700">
            {summary?.inactive_low_stock_count ?? "—"}
          </p>
        </Card>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3">
        <form
          onSubmit={handleSearchSubmit}
          className="flex flex-1 flex-wrap items-center gap-3 rounded-xl border border-stone-200 bg-stone-50/70 p-3.5"
        >
          <div className="min-w-[200px] flex-1">
            <label htmlFor="low-stock-search" className="sr-only">
              Search low-stock SKUs, names, barcodes, or categories
            </label>
            <input
              id="low-stock-search"
              type="search"
              placeholder="Search SKU, product, barcode, or category..."
              value={searchInput}
              onChange={(event) => setSearchInput(event.target.value)}
              className="block min-h-11 w-full rounded-lg border border-stone-300 bg-white px-3.5 py-2 text-sm text-stone-900 placeholder:text-stone-400 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
            />
          </div>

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

          <label className="flex min-h-11 cursor-pointer items-center gap-2 rounded-lg border border-stone-200 bg-white px-3 py-2 text-sm text-stone-800">
            <input
              type="checkbox"
              checked={includeInactive}
              onChange={(event) => {
                setIncludeInactive(event.target.checked);
                setOffset(0);
              }}
              className="h-4 w-4 rounded border-stone-300 text-brand-600 focus:ring-brand-600"
            />
            <span>Include inactive</span>
          </label>

          <Button type="submit" variant="secondary">
            Search
          </Button>
          {hasActiveFilters ? (
            <Button type="button" variant="ghost" onClick={handleClearFilters}>
              Clear filters
            </Button>
          ) : null}
        </form>

        <div className="flex flex-wrap gap-2">
          <Link
            href="/admin/purchasing"
            className="inline-flex min-h-10 items-center justify-center rounded-lg border border-brand-600 bg-brand-700 px-3.5 py-2 text-sm font-semibold text-white hover:bg-brand-800 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
          >
            Draft Purchase Order
          </Link>
          <Button
            type="button"
            variant="secondary"
            disabled={isExporting}
            onClick={() => void handleExportCsv()}
          >
            {isExporting ? "Exporting..." : "Export Low-Stock CSV"}
          </Button>
          <Button type="button" variant="ghost" onClick={() => void loadReport()}>
            Refresh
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

      <div className="overflow-x-auto rounded-xl border border-stone-200 bg-white">
        <table className="w-full border-collapse text-left text-sm">
          <thead className="bg-stone-50 text-xs font-semibold uppercase tracking-wide text-stone-600">
            <tr>
              <th scope="col" className="px-4 py-3">
                Product
              </th>
              <th scope="col" className="px-4 py-3">
                Category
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
              <th scope="col" className="px-4 py-3 text-right">
                Shortfall
              </th>
              <th scope="col" className="px-4 py-3">
                Status
              </th>
              <th scope="col" className="px-4 py-3 text-right">
                Action
              </th>
            </tr>
          </thead>
          <tbody className="divide-y divide-stone-200">
            {isLoading ? (
              <tr>
                <td colSpan={9} className="px-4 py-8 text-center text-stone-500">
                  Loading low-stock report...
                </td>
              </tr>
            ) : items.length === 0 ? (
              <tr>
                <td colSpan={9} className="px-4 py-8 text-center text-stone-500">
                  No low-stock SKUs match the current filters.
                </td>
              </tr>
            ) : (
              items.map((item) => (
                <tr key={item.product_id} className="hover:bg-stone-50/70">
                  <td className="px-4 py-3">
                    <div className="font-semibold text-stone-900">{item.product_name}</div>
                    <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-xs text-stone-500">
                      <span className="font-mono">{item.sku}</span>
                      <span>·</span>
                      <span>{item.unit_display_label}</span>
                      {!item.is_active ? <Badge tone="neutral">Inactive</Badge> : null}
                    </div>
                  </td>
                  <td className="px-4 py-3 text-stone-700">{item.category_name}</td>
                  <td className="whitespace-nowrap px-4 py-3 text-right font-mono text-stone-800">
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
                  <td className="whitespace-nowrap px-4 py-3 text-right font-mono font-semibold text-amber-900">
                    {item.shortfall_qty}
                  </td>
                  <td className="whitespace-nowrap px-4 py-3">
                    {!item.in_stock ? (
                      <Badge className="border-red-200 bg-red-50 text-red-900">
                        Out of Stock
                      </Badge>
                    ) : (
                      <Badge tone="amber">Low Stock</Badge>
                    )}
                  </td>
                  <td className="whitespace-nowrap px-4 py-3 text-right">
                    <Link
                      href="/admin/inventory"
                      className="inline-flex min-h-9 items-center justify-center rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-xs font-semibold text-stone-900 hover:bg-stone-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
                    >
                      Restock in Inventory
                    </Link>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3 text-xs text-stone-600">
        <p>
          Showing {startIndex}–{endIndex} of {total} low-stock SKUs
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
    </div>
  );
}
