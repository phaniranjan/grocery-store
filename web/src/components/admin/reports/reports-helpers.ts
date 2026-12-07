import type { ReportsApiErrorPayload } from "@/lib/reports/types";

export function formatEur(rawAmount: string): string {
  const num = Number(rawAmount);
  if (!Number.isFinite(num)) {
    return `€${rawAmount}`;
  }
  const abs = Math.abs(num).toFixed(2);
  return num < 0 ? `-€${abs}` : `€${abs}`;
}

export function formatVatRatePercent(rate: string | null | undefined): string {
  if (!rate) {
    return "Mixed / N/A";
  }
  const pct = Number(rate) * 100;
  if (!Number.isFinite(pct)) {
    return rate;
  }
  const formatted = Number.isInteger(pct) ? pct.toFixed(0) : pct.toFixed(1).replace(/\.0$/, "");
  return `${formatted}% (${rate})`;
}

export function getDefaultUtcDateRange(daysBack = 6): { from: string; to: string } {
  const now = new Date();
  const toUtc = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate()));
  const fromUtc = new Date(toUtc.getTime() - daysBack * 24 * 60 * 60 * 1000);
  return {
    from: fromUtc.toISOString().slice(0, 10),
    to: toUtc.toISOString().slice(0, 10),
  };
}

export async function parseReportBffError(
  response: Response,
  fallbackMessage: string,
): Promise<string> {
  try {
    const payload = (await response.json()) as Partial<ReportsApiErrorPayload>;
    const message = payload.error?.message || fallbackMessage;
    const rawDetails = Array.isArray(payload.error?.details) ? payload.error.details : [];
    const formatted = rawDetails
      .map((detail) => {
        if (typeof detail.total === "number" && typeof detail.max_rows === "number") {
          return `Matching rows: ${detail.total} (limit ${detail.max_rows})`;
        }
        if (typeof detail.from === "string" && typeof detail.to === "string") {
          return typeof detail.max_days === "number"
            ? `${detail.from} to ${detail.to} (max ${detail.max_days} days)`
            : `${detail.from} to ${detail.to}`;
        }
        if (typeof detail.msg === "string") {
          const loc = Array.isArray(detail.loc)
            ? detail.loc.filter((seg) => seg !== "body").join(".")
            : "";
          return loc ? `${loc}: ${detail.msg}` : detail.msg;
        }
        return "";
      })
      .filter(Boolean);
    return formatted.length > 0 ? `${message} (${formatted.join("; ")})` : message;
  } catch {
    return fallbackMessage;
  }
}

export async function downloadReportCsv(
  href: string,
  fallbackFilename: string,
): Promise<{ ok: true } | { ok: false; sessionExpired: boolean; message: string }> {
  try {
    const response = await fetch(href, {
      method: "GET",
      credentials: "same-origin",
    });
    if (response.status === 401) {
      return { ok: false, sessionExpired: true, message: "Session expired." };
    }
    if (!response.ok) {
      return {
        ok: false,
        sessionExpired: false,
        message: await parseReportBffError(response, "Unable to export CSV report."),
      };
    }

    const csvText = await response.text();
    const disposition = response.headers.get("content-disposition") || "";
    const filenameMatch = /filename="?([^";]+)"?/i.exec(disposition);
    const downloadName = filenameMatch?.[1] || fallbackFilename;

    const blob = new Blob([csvText], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = downloadName;
    link.click();
    URL.revokeObjectURL(url);
    return { ok: true };
  } catch {
    return {
      ok: false,
      sessionExpired: false,
      message: "Network error while exporting CSV report. Please try again.",
    };
  }
}
