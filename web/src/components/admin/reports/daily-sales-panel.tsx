"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  formatEur,
  parseReportBffError,
} from "@/components/admin/reports/reports-helpers";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type { DailySalesReportResponse } from "@/lib/reports/types";

export interface DailySalesPanelProps {
  dateFrom: string;
  dateTo: string;
  onDateRangeChange: (nextFrom: string, nextTo: string) => void;
  onSessionExpired: () => void;
}

export function DailySalesPanel({
  dateFrom,
  dateTo,
  onDateRangeChange,
  onSessionExpired,
}: DailySalesPanelProps) {
  const [fromInput, setFromInput] = useState(dateFrom);
  const [toInput, setToInput] = useState(dateTo);
  const [report, setReport] = useState<DailySalesReportResponse | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  useEffect(() => {
    setFromInput(dateFrom);
    setToInput(dateTo);
  }, [dateFrom, dateTo]);

  const loadSales = useCallback(async () => {
    setIsLoading(true);
    setErrorMessage(null);
    try {
      const params = new URLSearchParams({ from: dateFrom, to: dateTo });
      const response = await fetch(`/api/admin/reports/daily-sales?${params.toString()}`, {
        method: "GET",
        credentials: "same-origin",
      });
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        setErrorMessage(await parseReportBffError(response, "Unable to load daily sales report."));
        return;
      }
      const data = (await response.json()) as DailySalesReportResponse;
      setReport(data);
    } catch {
      setErrorMessage("Network error while loading daily sales report.");
    } finally {
      setIsLoading(false);
    }
  }, [dateFrom, dateTo, onSessionExpired]);

  useEffect(() => {
    void loadSales();
  }, [loadSales]);

  function handleApply(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    onDateRangeChange(fromInput, toInput);
  }

  const totals = report?.totals;
  const rows = report?.rows ?? [];

  return (
    <div className="space-y-5">
      <form
        onSubmit={handleApply}
        className="flex flex-wrap items-end gap-3 rounded-xl border border-stone-200 bg-stone-50/70 p-3.5"
      >
        <div>
          <label htmlFor="sales-date-from" className="block text-xs font-medium text-stone-700">
            From (UTC)
          </label>
          <input
            id="sales-date-from"
            type="date"
            value={fromInput}
            onChange={(event) => setFromInput(event.target.value)}
            className="mt-1 min-h-10 rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
          />
        </div>
        <div>
          <label htmlFor="sales-date-to" className="block text-xs font-medium text-stone-700">
            To (UTC)
          </label>
          <input
            id="sales-date-to"
            type="date"
            value={toInput}
            onChange={(event) => setToInput(event.target.value)}
            className="mt-1 min-h-10 rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
          />
        </div>
        <Button type="submit" variant="secondary">
          Apply Range
        </Button>
        <Button type="button" variant="ghost" onClick={() => void loadSales()}>
          Refresh
        </Button>
      </form>

      {errorMessage ? (
        <div
          role="alert"
          className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800"
        >
          {errorMessage}
        </div>
      ) : null}

      <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
        <Card className="p-4">
          <p className="text-xs font-medium text-stone-500">Settled Orders</p>
          <p className="mt-1 text-2xl font-bold text-stone-900">
            {totals ? totals.order_count : "—"}
          </p>
        </Card>
        <Card className="p-4">
          <p className="text-xs font-medium text-stone-500">Gross Sales</p>
          <p className="mt-1 text-2xl font-bold text-stone-900">
            {totals ? formatEur(totals.gross_sales_incl_vat) : "—"}
          </p>
        </Card>
        <Card className="p-4">
          <p className="text-xs font-medium text-stone-500">Promo Discounts</p>
          <p className="mt-1 text-2xl font-bold text-stone-700">
            {totals ? formatEur(totals.discount_total) : "—"}
          </p>
        </Card>
        <Card className="p-4">
          <p className="text-xs font-medium text-stone-500">Succeeded Refunds</p>
          <p className="mt-1 text-2xl font-bold text-red-700">
            {totals ? formatEur(totals.refunded_total) : "—"}
          </p>
        </Card>
        <Card className="p-4">
          <p className="text-xs font-medium text-stone-500">Net Revenue</p>
          <p className="mt-1 text-2xl font-bold text-brand-800">
            {totals ? formatEur(totals.net_sales_incl_vat) : "—"}
          </p>
        </Card>
      </div>

      <div className="overflow-x-auto rounded-xl border border-stone-200 bg-white">
        <table className="w-full border-collapse text-left text-sm">
          <thead className="bg-stone-50 text-xs font-semibold uppercase tracking-wide text-stone-600">
            <tr>
              <th scope="col" className="px-3.5 py-3">
                Date (UTC)
              </th>
              <th scope="col" className="px-3.5 py-3 text-right">
                Orders
              </th>
              <th scope="col" className="px-3.5 py-3 text-right">
                Cancelled
              </th>
              <th scope="col" className="px-3.5 py-3 text-right">
                Discounts
              </th>
              <th scope="col" className="px-3.5 py-3 text-right">
                Delivery
              </th>
              <th scope="col" className="px-3.5 py-3 text-right">
                DRS
              </th>
              <th scope="col" className="px-3.5 py-3 text-right">
                VAT
              </th>
              <th scope="col" className="px-3.5 py-3 text-right">
                Gross
              </th>
              <th scope="col" className="px-3.5 py-3 text-right">
                Refunds
              </th>
              <th scope="col" className="px-3.5 py-3 text-right">
                Net Sales
              </th>
            </tr>
          </thead>
          <tbody className="divide-y divide-stone-200">
            {isLoading ? (
              <tr>
                <td colSpan={10} className="px-4 py-8 text-center text-stone-500">
                  Loading daily sales...
                </td>
              </tr>
            ) : rows.length === 0 ? (
              <tr>
                <td colSpan={10} className="px-4 py-8 text-center text-stone-500">
                  No daily sales records in the selected period.
                </td>
              </tr>
            ) : (
              rows.map((row) => (
                <tr key={row.date} className="hover:bg-stone-50/70">
                  <td className="whitespace-nowrap px-3.5 py-2.5 font-mono text-xs text-stone-900">
                    {row.date}
                  </td>
                  <td className="whitespace-nowrap px-3.5 py-2.5 text-right font-mono">
                    {row.order_count}
                  </td>
                  <td className="whitespace-nowrap px-3.5 py-2.5 text-right font-mono text-stone-600">
                    {row.cancelled_order_count}
                  </td>
                  <td className="whitespace-nowrap px-3.5 py-2.5 text-right font-mono text-stone-700">
                    {formatEur(row.discount_total)}
                  </td>
                  <td className="whitespace-nowrap px-3.5 py-2.5 text-right font-mono text-stone-700">
                    {formatEur(row.delivery_fee_total)}
                  </td>
                  <td className="whitespace-nowrap px-3.5 py-2.5 text-right font-mono text-stone-700">
                    {formatEur(row.deposit_total)}
                  </td>
                  <td className="whitespace-nowrap px-3.5 py-2.5 text-right font-mono text-stone-700">
                    {formatEur(row.vat_total)}
                  </td>
                  <td className="whitespace-nowrap px-3.5 py-2.5 text-right font-mono font-semibold text-stone-900">
                    {formatEur(row.gross_sales_incl_vat)}
                  </td>
                  <td className="whitespace-nowrap px-3.5 py-2.5 text-right font-mono text-red-700">
                    {formatEur(row.refunded_total)}
                  </td>
                  <td className="whitespace-nowrap px-3.5 py-2.5 text-right font-mono font-semibold text-brand-800">
                    {formatEur(row.net_sales_incl_vat)}
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
