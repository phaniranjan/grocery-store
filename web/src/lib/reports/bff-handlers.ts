import { unwrapApiResult } from "@/lib/api/client";
import { ApiClientError, toApiClientError } from "@/lib/api/errors";
import { withAdminSession, type BffHandlerDeps } from "@/lib/auth/bff-handlers";
import { MANAGER_ROLES } from "@/lib/auth/roles";
import type { ReconciliationRunStatus } from "@/lib/reports/types";

const ISO_DATE_PATTERN = /^\d{4}-\d{2}-\d{2}$/;
const VALID_RECON_STATUSES: ReadonlySet<string> = new Set([
  "RUNNING",
  "MATCHED",
  "MISMATCH_FOUND",
  "FAILED",
]);

function jsonBffError(
  status: number,
  code: string,
  message: string,
  details?: unknown,
): Response {
  return Response.json(
    {
      error: {
        code,
        message,
        ...(details !== undefined ? { details } : {}),
      },
    },
    { status, headers: { "Cache-Control": "no-store" } },
  );
}

function mapApiClientError(error: ApiClientError): Response {
  const status = error.status === 0 ? 503 : error.status;
  return jsonBffError(
    status,
    error.code,
    error.status === 0 ? "Reporting service is temporarily unavailable." : error.message,
    error.details ?? undefined,
  );
}

function parseNonNegativeInt(raw: string | null, fallback: number): number {
  if (!raw) {
    return fallback;
  }
  const parsed = Number.parseInt(raw, 10);
  if (!Number.isFinite(parsed) || parsed < 0) {
    return fallback;
  }
  return parsed;
}

function validateOptionalIsoDate(raw: string | null): string | undefined | Response {
  const trimmed = raw?.trim();
  if (!trimmed) {
    return undefined;
  }
  if (!ISO_DATE_PATTERN.test(trimmed)) {
    return jsonBffError(
      422,
      "INVALID_DATE_RANGE",
      "Report dates must use YYYY-MM-DD format.",
    );
  }
  const parsed = new Date(`${trimmed}T00:00:00Z`);
  if (Number.isNaN(parsed.getTime()) || parsed.toISOString().slice(0, 10) !== trimmed) {
    return jsonBffError(422, "INVALID_DATE_RANGE", "Report date is not a valid calendar date.");
  }
  return trimmed;
}

function validateOutputFormat(raw: string | null): "json" | "csv" | Response {
  const cleaned = raw?.trim().toLowerCase() || "json";
  if (cleaned === "json" || cleaned === "csv") {
    return cleaned;
  }
  return jsonBffError(422, "INVALID_REPORT_FORMAT", "Unsupported report format. Use json or csv.");
}

async function forwardCsvExport(
  targetUrl: string,
  accessToken: string,
  fetchImpl: typeof fetch,
  fallbackFilename: string,
): Promise<Response> {
  let backendResponse: Response;
  try {
    backendResponse = await fetchImpl(targetUrl, {
      method: "GET",
      headers: { Authorization: `Bearer ${accessToken}` },
    });
  } catch (cause) {
    return mapApiClientError(toApiClientError({ status: 0, cause }));
  }

  if (!backendResponse.ok) {
    let errorBody: unknown = null;
    try {
      errorBody = await backendResponse.json();
    } catch {
      errorBody = null;
    }
    return mapApiClientError(
      toApiClientError({
        status: backendResponse.status,
        errorBody,
        responseHeaders: backendResponse.headers,
      }),
    );
  }

  const csvBody = await backendResponse.text();
  const contentDisposition =
    backendResponse.headers.get("content-disposition") ||
    `attachment; filename="${fallbackFilename}"`;
  return new Response(csvBody, {
    status: 200,
    headers: {
      "Content-Type": "text/csv; charset=utf-8",
      "Content-Disposition": contentDisposition,
      "Cache-Control": "no-store",
    },
  });
}

export async function handleLowStockReportGet(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const formatResult = validateOutputFormat(url.searchParams.get("format"));
  if (formatResult instanceof Response) {
    return formatResult;
  }

  const q = url.searchParams.get("q")?.trim() || undefined;
  const outOfStockOnly = url.searchParams.get("out_of_stock_only") === "true";
  const includeInactive = url.searchParams.get("include_inactive") === "true";
  const limit = Math.min(100, Math.max(1, parseNonNegativeInt(url.searchParams.get("limit"), 25)));
  const offset = parseNonNegativeInt(url.searchParams.get("offset"), 0);

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken, apiBaseUrl, fetchImpl }) => {
      if (formatResult === "csv") {
        const params = new URLSearchParams({ format: "csv" });
        if (q) {
          params.set("q", q);
        }
        if (outOfStockOnly) {
          params.set("out_of_stock_only", "true");
        }
        if (includeInactive) {
          params.set("include_inactive", "true");
        }
        return forwardCsvExport(
          `${apiBaseUrl}/api/v1/admin/reports/low-stock?${params.toString()}`,
          accessToken,
          fetchImpl,
          "low-stock-report.csv",
        );
      }

      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/reports/low-stock", {
            headers: { Authorization: `Bearer ${accessToken}` },
            params: {
              query: {
                q: q ?? null,
                out_of_stock_only: outOfStockOnly,
                include_inactive: includeInactive,
                limit,
                offset,
                format: "json",
              },
            },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error);
        }
        return jsonBffError(503, "REPORTING_SERVICE_UNAVAILABLE", "Unable to load low-stock report.");
      }
    },
  );
}

export async function handleDailySalesReportGet(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const fromDate = validateOptionalIsoDate(url.searchParams.get("from"));
  if (fromDate instanceof Response) {
    return fromDate;
  }
  const toDate = validateOptionalIsoDate(url.searchParams.get("to"));
  if (toDate instanceof Response) {
    return toDate;
  }

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/reports/daily-sales", {
            headers: { Authorization: `Bearer ${accessToken}` },
            params: {
              query: {
                from: fromDate ?? null,
                to: toDate ?? null,
              },
            },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error);
        }
        return jsonBffError(
          503,
          "REPORTING_SERVICE_UNAVAILABLE",
          "Unable to load daily sales report.",
        );
      }
    },
  );
}

export async function handleVatSummaryReportGet(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const formatResult = validateOutputFormat(url.searchParams.get("format"));
  if (formatResult instanceof Response) {
    return formatResult;
  }
  const fromDate = validateOptionalIsoDate(url.searchParams.get("from"));
  if (fromDate instanceof Response) {
    return fromDate;
  }
  const toDate = validateOptionalIsoDate(url.searchParams.get("to"));
  if (toDate instanceof Response) {
    return toDate;
  }

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken, apiBaseUrl, fetchImpl }) => {
      if (formatResult === "csv") {
        const params = new URLSearchParams({ format: "csv" });
        if (fromDate) {
          params.set("from", fromDate);
        }
        if (toDate) {
          params.set("to", toDate);
        }
        return forwardCsvExport(
          `${apiBaseUrl}/api/v1/admin/reports/vat-summary?${params.toString()}`,
          accessToken,
          fetchImpl,
          "irish-vat-summary.csv",
        );
      }

      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/reports/vat-summary", {
            headers: { Authorization: `Bearer ${accessToken}` },
            params: {
              query: {
                from: fromDate ?? null,
                to: toDate ?? null,
                format: "json",
              },
            },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error);
        }
        return jsonBffError(
          503,
          "REPORTING_SERVICE_UNAVAILABLE",
          "Unable to load VAT summary report.",
        );
      }
    },
  );
}

export async function handleReconciliationReportGet(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const rawStatus = url.searchParams.get("status")?.trim().toUpperCase() || null;
  if (rawStatus && !VALID_RECON_STATUSES.has(rawStatus)) {
    return jsonBffError(422, "INVALID_RECONCILIATION_STATUS", "Unsupported reconciliation status.");
  }
  const statusFilter = rawStatus as ReconciliationRunStatus | null;
  const limit = Math.min(100, Math.max(1, parseNonNegativeInt(url.searchParams.get("limit"), 20)));
  const offset = parseNonNegativeInt(url.searchParams.get("offset"), 0);

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/reports/reconciliation", {
            headers: { Authorization: `Bearer ${accessToken}` },
            params: {
              query: {
                status: statusFilter,
                limit,
                offset,
              },
            },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error);
        }
        return jsonBffError(
          503,
          "REPORTING_SERVICE_UNAVAILABLE",
          "Unable to load reconciliation runs.",
        );
      }
    },
  );
}
