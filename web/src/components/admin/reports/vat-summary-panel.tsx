"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  downloadReportCsv,
  formatEur,
  formatVatRatePercent,
  parseReportBffError,
} from "@/components/admin/reports/reports-helpers";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type { VatSummaryReportResponse } from "@/lib/reports/types";

export interface VatSummaryPanelProps {
  dateFrom: string;
  dateTo: string;
  onDateRangeChange: (nextFrom: string, nextTo: string) => void;
  onSessionExpired: () => void;
}

export function VatSummaryPanel({
  dateFrom,
  dateTo,
  onDateRangeChange,
  onSessionExpired,
}: VatSummaryPanelProps) {
  const [fromInput, setFromInput] = useState(dateFrom);
  const [toInput, setToInput] = useState(dateTo);
  const [report, setReport] = useState<VatSummaryReportResponse | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [isExporting, setIsExporting] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  useEffect(() => {
    setFromInput(dateFrom);
    setToInput(dateTo);
  }, [dateFrom, dateTo]);

  const loadVatSummary = useCallback(async () => {
    setIsLoading(true);
    setErrorMessage(null);
    try {
      const params = new URLSearchParams({ from: dateFrom, to: dateTo });
      const response = await fetch(`/api/admin/reports/vat-summary?${params.toString()}`, {
        method: "GET",
        credentials: "same-origin",
      });
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        setErrorMessage(await parseReportBffError(response, "Unable to load VAT summary report."));
        return;
      }
      const data = (await response.json()) as VatSummaryReportResponse;
      setReport(data);
    } catch {
      setErrorMessage("Network error while loading VAT summary report.");
    } finally {
      setIsLoading(false);
    }
  }, [dateFrom, dateTo, onSessionExpired]);

  useEffect(() => {
    void loadVatSummary();
  }, [loadVatSummary]);

  function handleApply(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    onDateRangeChange(fromInput, toInput);
  }

  async function handleExportCsv() {
    setErrorMessage(null);
    setIsExporting(true);
    try {
      const params = new URLSearchParams({ from: dateFrom, to: dateTo, format: "csv" });
      const outcome = await downloadReportCsv(
        `/api/admin/reports/vat-summary?${params.toString()}`,
        `irish-vat-summary-${dateFrom}-to-${dateTo}.csv`,
      );
      if (!outcome.ok) {
        if (outcome.sessionExpired) {
          onSessionExpired();
          return;
        }
        setErrorMessage(outcome.message);
      }
    } finally {
      setIsExporting(false);
    }
  }

  const totals = report?.totals;
  const buckets = report?.buckets ?? [];

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <form
          onSubmit={handleApply}
          className="flex flex-1 flex-wrap items-end gap-3 rounded-xl border border-stone-200 bg-stone-50/70 p-3.5"
        >
          <div>
            <label htmlFor="vat-date-from" className="block text-xs font-medium text-stone-700">
              From (UTC)
            </label>
            <input
              id="vat-date-from"
              type="date"
              value={fromInput}
              onChange={(event) => setFromInput(event.target.value)}
              className="mt-1 min-h-10 rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
            />
          </div>
          <div>
            <label htmlFor="vat-date-to" className="block text-xs font-medium text-stone-700">
              To (UTC)
            </label>
            <input
              id="vat-date-to"
              type="date"
              value={toInput}
              onChange={(event) => setToInput(event.target.value)}
              className="mt-1 min-h-10 rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
            />
          </div>
          <Button type="submit" variant="secondary">
            Apply Range
          </Button>
        </form>

        <div className="flex flex-wrap gap-2">
          <Button
            type="button"
            variant="primary"
            disabled={isExporting}
            onClick={() => void handleExportCsv()}
          >
            {isExporting ? "Exporting..." : "Export VAT Summary CSV"}
          </Button>
          <Button type="button" variant="ghost" onClick={() => void loadVatSummary()}>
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

      <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
        <Card className="p-4">
          <p className="text-xs font-medium text-stone-500">Settled Orders</p>
          <p className="mt-1 text-2xl font-bold text-stone-900">
            {totals ? totals.settled_order_count : "—"}
          </p>
        </Card>
        <Card className="p-4">
          <p className="text-xs font-medium text-stone-500">Net Excl. VAT</p>
          <p className="mt-1 text-2xl font-bold text-stone-900">
            {totals ? formatEur(totals.net_excl_vat_total) : "—"}
          </p>
        </Card>
        <Card className="p-4">
          <p className="text-xs font-medium text-stone-500">VAT Total</p>
          <p className="mt-1 text-2xl font-bold text-amber-800">
            {totals ? formatEur(totals.vat_total) : "—"}
          </p>
        </Card>
        <Card className="p-4">
          <p className="text-xs font-medium text-stone-500">DRS Deposits (0% VAT)</p>
          <p className="mt-1 text-2xl font-bold text-stone-800">
            {totals ? formatEur(totals.drs_deposit_total) : "—"}
          </p>
        </Card>
        <Card className="p-4">
          <p className="text-xs font-medium text-stone-500">Net After Refunds</p>
          <p className="mt-1 text-2xl font-bold text-brand-800">
            {totals ? formatEur(totals.net_settled_after_refunds) : "—"}
          </p>
        </Card>
      </div>

      <div className="overflow-x-auto rounded-xl border border-stone-200 bg-white">
        <table className="w-full border-collapse text-left text-sm">
          <thead className="bg-stone-50 text-xs font-semibold uppercase tracking-wide text-stone-600">
            <tr>
              <th scope="col" className="px-4 py-3">
                Tax / Fee Bucket
              </th>
              <th scope="col" className="px-4 py-3">
                Rate
              </th>
              <th scope="col" className="px-4 py-3 text-right">
                Orders
              </th>
              <th scope="col" className="px-4 py-3 text-right">
                Lines
              </th>
              <th scope="col" className="px-4 py-3 text-right">
                Net Excl. VAT
              </th>
              <th scope="col" className="px-4 py-3 text-right">
                VAT Amount
              </th>
              <th scope="col" className="px-4 py-3 text-right">
                Gross Incl. VAT
              </th>
            </tr>
          </thead>
          <tbody className="divide-y divide-stone-200">
            {isLoading ? (
              <tr>
                <td colSpan={7} className="px-4 py-8 text-center text-stone-500">
                  Loading Irish VAT &amp; DRS breakdown...
                </td>
              </tr>
            ) : buckets.length === 0 ? (
              <tr>
                <td colSpan={7} className="px-4 py-8 text-center text-stone-500">
                  No settled orders in the selected period.
                </td>
              </tr>
            ) : (
              buckets.map((bucket) => (
                <tr key={bucket.bucket_code} className="hover:bg-stone-50/70">
                  <td className="px-4 py-3">
                    <div className="font-semibold text-stone-900">{bucket.bucket_label}</div>
                    <div className="font-mono text-xs text-stone-500">{bucket.bucket_code}</div>
                  </td>
                  <td className="whitespace-nowrap px-4 py-3 font-mono text-xs text-stone-700">
                    {formatVatRatePercent(bucket.vat_rate)}
                  </td>
                  <td className="whitespace-nowrap px-4 py-3 text-right font-mono">
                    {bucket.order_count}
                  </td>
                  <td className="whitespace-nowrap px-4 py-3 text-right font-mono text-stone-600">
                    {bucket.line_count}
                  </td>
                  <td className="whitespace-nowrap px-4 py-3 text-right font-mono text-stone-900">
                    {formatEur(bucket.net_excl_vat)}
                  </td>
                  <td className="whitespace-nowrap px-4 py-3 text-right font-mono font-semibold text-amber-900">
                    {formatEur(bucket.vat_amount)}
                  </td>
                  <td className="whitespace-nowrap px-4 py-3 text-right font-mono font-semibold text-stone-900">
                    {formatEur(bucket.gross_incl_vat)}
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      {totals ? (
        <div className="rounded-xl border border-stone-200 bg-stone-50 p-4 text-xs text-stone-700">
          <div className="flex flex-wrap items-center justify-between gap-4">
            <span>
              Gross settled orders ({totals.settled_order_count}, incl.{" "}
              {totals.cancelled_settled_order_count} later cancelled):{" "}
              <strong className="font-mono text-stone-900">
                {formatEur(totals.gross_orders_total)}
              </strong>
            </span>
            <span>
              Succeeded refunds in period:{" "}
              <strong className="font-mono text-red-700">
                -{formatEur(totals.refunded_total)}
              </strong>
            </span>
            <span>
              Net settled total:{" "}
              <strong className="font-mono text-brand-800">
                {formatEur(totals.net_settled_after_refunds)}
              </strong>
            </span>
          </div>
        </div>
      ) : null}
    </div>
  );
}
