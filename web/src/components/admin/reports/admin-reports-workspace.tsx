"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useRef, useState } from "react";
import { AdminPortalHeader } from "@/components/admin/admin-session-gate";
import { DailySalesPanel } from "@/components/admin/reports/daily-sales-panel";
import { LowStockReportPanel } from "@/components/admin/reports/low-stock-report-panel";
import { ReconciliationPanel } from "@/components/admin/reports/reconciliation-panel";
import { getDefaultUtcDateRange } from "@/components/admin/reports/reports-helpers";
import { VatSummaryPanel } from "@/components/admin/reports/vat-summary-panel";
import { Card } from "@/components/ui/card";
import type { AuthenticatedUser } from "@/lib/auth/roles";

type ReportsTab = "low-stock" | "daily-sales" | "vat-summary" | "reconciliation";

export interface AdminReportsWorkspaceProps {
  user: AuthenticatedUser;
}

export function AdminReportsWorkspace({ user }: AdminReportsWorkspaceProps) {
  const router = useRouter();
  const routerRef = useRef(router);
  routerRef.current = router;

  const [activeTab, setActiveTab] = useState<ReportsTab>("low-stock");
  const initialRange = useRef(getDefaultUtcDateRange(6)).current;
  const [dateFrom, setDateFrom] = useState(initialRange.from);
  const [dateTo, setDateTo] = useState(initialRange.to);

  const handleSessionExpired = useCallback(() => {
    routerRef.current.replace("/admin/login?reason=session_expired");
  }, []);

  function handleDateRangeChange(nextFrom: string, nextTo: string) {
    setDateFrom(nextFrom);
    setDateTo(nextTo);
  }

  return (
    <div className="space-y-6">
      <Card className="p-6 sm:p-8">
        <AdminPortalHeader
          user={user}
          showLogout={false}
          title="Operational Reports"
          subtitle="Review low-stock replenishment alerts, daily sales and refund totals, Irish VAT & Re-turn DRS summaries, and Stripe payment reconciliation."
        />

        <div className="mt-5 flex flex-wrap items-center justify-between gap-3">
          <div role="tablist" aria-label="Operational report views" className="flex flex-wrap gap-2">
            {(
              [
                ["low-stock", "Low Stock"],
                ["daily-sales", "Daily Sales"],
                ["vat-summary", "Irish VAT & DRS"],
                ["reconciliation", "Reconciliation"],
              ] as const
            ).map(([tabKey, label]) => {
              const selected = activeTab === tabKey;
              return (
                <button
                  key={tabKey}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  onClick={() => setActiveTab(tabKey)}
                  className={
                    selected
                      ? "rounded-lg bg-brand-700 px-3.5 py-2 text-sm font-semibold text-white"
                      : "rounded-lg border border-stone-300 bg-white px-3.5 py-2 text-sm font-semibold text-stone-700 hover:bg-stone-50"
                  }
                >
                  {label}
                </button>
              );
            })}
          </div>

          <Link
            href="/admin"
            className="inline-flex min-h-11 items-center justify-center rounded-lg border border-stone-300 bg-white px-4 py-2 text-sm font-semibold text-stone-900 hover:bg-stone-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
          >
            Admin Home
          </Link>
        </div>

        <div className="mt-6">
          {activeTab === "low-stock" ? (
            <LowStockReportPanel onSessionExpired={handleSessionExpired} />
          ) : null}

          {activeTab === "daily-sales" ? (
            <DailySalesPanel
              dateFrom={dateFrom}
              dateTo={dateTo}
              onDateRangeChange={handleDateRangeChange}
              onSessionExpired={handleSessionExpired}
            />
          ) : null}

          {activeTab === "vat-summary" ? (
            <VatSummaryPanel
              dateFrom={dateFrom}
              dateTo={dateTo}
              onDateRangeChange={handleDateRangeChange}
              onSessionExpired={handleSessionExpired}
            />
          ) : null}

          {activeTab === "reconciliation" ? (
            <ReconciliationPanel onSessionExpired={handleSessionExpired} />
          ) : null}
        </div>
      </Card>
    </div>
  );
}
