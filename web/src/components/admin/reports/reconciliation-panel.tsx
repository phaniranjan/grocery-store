"use client";

import { useCallback, useEffect, useId, useState } from "react";
import {
  formatEur,
  parseReportBffError,
} from "@/components/admin/reports/reports-helpers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type {
  ReconciliationRunListResponse,
  ReconciliationRunResponse,
  ReconciliationRunStatus,
} from "@/lib/reports/types";

const PAGE_SIZE = 20;

export interface ReconciliationPanelProps {
  onSessionExpired: () => void;
}

function StatusBadge({ status }: { status: string }) {
  if (status === "MATCHED") {
    return <Badge tone="brand">MATCHED</Badge>;
  }
  if (status === "MISMATCH_FOUND" || status === "FAILED") {
    return <Badge className="border-red-200 bg-red-50 text-red-900">{status}</Badge>;
  }
  return <Badge tone="amber">{status}</Badge>;
}

export function ReconciliationPanel({ onSessionExpired }: ReconciliationPanelProps) {
  const statusSelectId = useId();
  const [statusFilter, setStatusFilter] = useState<"" | ReconciliationRunStatus>("");
  const [offset, setOffset] = useState(0);
  const [runs, setRuns] = useState<ReconciliationRunResponse[]>([]);
  const [total, setTotal] = useState(0);
  const [isLoading, setIsLoading] = useState(true);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const loadRuns = useCallback(async () => {
    setIsLoading(true);
    setErrorMessage(null);
    try {
      const params = new URLSearchParams({
        limit: String(PAGE_SIZE),
        offset: String(offset),
      });
      if (statusFilter) {
        params.set("status", statusFilter);
      }
      const response = await fetch(`/api/admin/reports/reconciliation?${params.toString()}`, {
        method: "GET",
        credentials: "same-origin",
      });
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        setErrorMessage(
          await parseReportBffError(response, "Unable to load Stripe reconciliation runs."),
        );
        return;
      }
      const data = (await response.json()) as ReconciliationRunListResponse;
      setRuns(data.items);
      setTotal(data.total);
    } catch {
      setErrorMessage("Network error while loading Stripe reconciliation runs.");
    } finally {
      setIsLoading(false);
    }
  }, [offset, onSessionExpired, statusFilter]);

  useEffect(() => {
    void loadRuns();
  }, [loadRuns]);

  const hasPrev = offset > 0;
  const hasNext = offset + runs.length < total;
  const startIndex = total === 0 ? 0 : offset + 1;
  const endIndex = offset + runs.length;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <label htmlFor={statusSelectId} className="block text-xs font-medium text-stone-700">
            Filter by reconciliation status
          </label>
          <select
            id={statusSelectId}
            value={statusFilter}
            onChange={(event) => {
              setStatusFilter(event.target.value as "" | ReconciliationRunStatus);
              setOffset(0);
            }}
            className="mt-1 min-h-10 rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
          >
            <option value="">All statuses</option>
            <option value="MATCHED">MATCHED</option>
            <option value="MISMATCH_FOUND">MISMATCH_FOUND</option>
            <option value="FAILED">FAILED</option>
            <option value="RUNNING">RUNNING</option>
          </select>
        </div>

        <Button type="button" variant="ghost" onClick={() => void loadRuns()}>
          Refresh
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

      <div className="overflow-x-auto rounded-xl border border-stone-200 bg-white">
        <table className="w-full border-collapse text-left text-sm">
          <thead className="bg-stone-50 text-xs font-semibold uppercase tracking-wide text-stone-600">
            <tr>
              <th scope="col" className="px-4 py-3">
                Period Window (UTC)
              </th>
              <th scope="col" className="px-4 py-3">
                Status
              </th>
              <th scope="col" className="px-4 py-3 text-right">
                Stripe Net
              </th>
              <th scope="col" className="px-4 py-3 text-right">
                Ledger Net
              </th>
              <th scope="col" className="px-4 py-3 text-right">
                Discrepancies
              </th>
              <th scope="col" className="px-4 py-3">
                Completed
              </th>
            </tr>
          </thead>
          <tbody className="divide-y divide-stone-200">
            {isLoading ? (
              <tr>
                <td colSpan={6} className="px-4 py-8 text-center text-stone-500">
                  Loading Stripe reconciliation runs...
                </td>
              </tr>
            ) : runs.length === 0 ? (
              <tr>
                <td colSpan={6} className="px-4 py-8 text-center text-stone-500">
                  No reconciliation runs recorded yet.
                </td>
              </tr>
            ) : (
              runs.map((run) => (
                <tr key={run.id} className="hover:bg-stone-50/70">
                  <td className="px-4 py-3 font-mono text-xs text-stone-800">
                    <div>{run.period_start.slice(0, 10)} → {run.period_end.slice(0, 10)}</div>
                    <div className="text-stone-400">Run #{run.id.slice(0, 8)}</div>
                  </td>
                  <td className="whitespace-nowrap px-4 py-3">
                    <StatusBadge status={run.status} />
                  </td>
                  <td className="whitespace-nowrap px-4 py-3 text-right font-mono text-stone-900">
                    {formatEur(run.stripe_net_eur)}
                  </td>
                  <td className="whitespace-nowrap px-4 py-3 text-right font-mono text-stone-900">
                    {formatEur(run.ledger_net_eur)}
                  </td>
                  <td className="whitespace-nowrap px-4 py-3 text-right font-mono font-semibold text-stone-900">
                    {run.discrepancy_count}
                  </td>
                  <td className="whitespace-nowrap px-4 py-3 text-xs text-stone-600">
                    {run.completed_at ? new Date(run.completed_at).toLocaleString() : "Pending"}
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3 text-xs text-stone-600">
        <p>
          Showing {startIndex}–{endIndex} of {total} runs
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
