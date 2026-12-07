import type { components } from "@/lib/api/generated/schema";

export type LowStockReportItem = components["schemas"]["LowStockReportItem"];
export type LowStockSummary = components["schemas"]["LowStockSummary"];
export type LowStockReportResponse = components["schemas"]["LowStockReportResponse"];

export type DailySalesRow = components["schemas"]["DailySalesRow"];
export type DailySalesTotals = components["schemas"]["DailySalesTotals"];
export type DailySalesReportResponse = components["schemas"]["DailySalesReportResponse"];

export type VatBucketReportRow = components["schemas"]["VatBucketReportRow"];
export type VatSummaryTotals = components["schemas"]["VatSummaryTotals"];
export type VatSummaryReportResponse = components["schemas"]["VatSummaryReportResponse"];

export type ReconciliationRunResponse = components["schemas"]["ReconciliationRunResponse"];
export type ReconciliationRunListResponse = components["schemas"]["ReconciliationRunListResponse"];
export type ReconciliationRunStatus = components["schemas"]["ReconciliationRunStatus"];

export interface ReportsErrorDetail {
  from?: string;
  to?: string;
  max_days?: number;
  total?: number;
  max_rows?: number;
  loc?: unknown;
  msg?: string;
  [key: string]: unknown;
}

export interface ReportsApiErrorPayload {
  error: {
    code: string;
    message: string;
    details?: ReportsErrorDetail[];
    request_id?: string;
  };
}
