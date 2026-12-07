import type { BadgeTone } from "@/components/ui/badge";
import type { DiscountType, PromotionLifecycleStatus } from "@/lib/promotions/types";

export async function parsePromotionsBffError(
  response: Response,
  fallbackMessage: string,
): Promise<string> {
  try {
    const payload = (await response.json()) as { error?: { message?: string } };
    if (payload?.error?.message) {
      return payload.error.message;
    }
  } catch {
    // ignore malformed error payloads
  }
  return fallbackMessage;
}

export function formatLifecycleStatusLabel(status: PromotionLifecycleStatus): string {
  switch (status) {
    case "LIVE":
      return "Live";
    case "SCHEDULED":
      return "Scheduled";
    case "EXPIRED":
      return "Expired";
    case "EXHAUSTED":
      return "Limit Reached";
    case "INACTIVE":
      return "Inactive";
  }
}

export function lifecycleStatusTone(status: PromotionLifecycleStatus): BadgeTone {
  switch (status) {
    case "LIVE":
      return "brand";
    case "SCHEDULED":
      return "amber";
    case "EXPIRED":
    case "EXHAUSTED":
    case "INACTIVE":
      return "neutral";
  }
}

export function formatDiscountSummary(params: {
  discountType: DiscountType;
  discountValue: string;
  maxDiscountEur?: string | null;
}): string {
  if (params.discountType === "PERCENTAGE") {
    const pct = Number(params.discountValue);
    const label = Number.isFinite(pct) ? `${pct}% off` : `${params.discountValue}% off`;
    if (params.maxDiscountEur) {
      return `${label} (max €${Number(params.maxDiscountEur).toFixed(2)})`;
    }
    return label;
  }
  const fixed = Number(params.discountValue);
  return Number.isFinite(fixed)
    ? `€${fixed.toFixed(2)} off`
    : `€${params.discountValue} off`;
}

export function toDatetimeLocalInputValue(isoString: string): string {
  const parsed = new Date(isoString);
  if (Number.isNaN(parsed.getTime())) {
    return "";
  }
  const year = parsed.getFullYear();
  const month = String(parsed.getMonth() + 1).padStart(2, "0");
  const day = String(parsed.getDate()).padStart(2, "0");
  const hours = String(parsed.getHours()).padStart(2, "0");
  const minutes = String(parsed.getMinutes()).padStart(2, "0");
  return `${year}-${month}-${day}T${hours}:${minutes}`;
}

export function toUtcIsoFromInput(rawValue: string): string | null {
  const trimmed = rawValue.trim();
  if (!trimmed) {
    return null;
  }
  const parsed = new Date(trimmed);
  if (Number.isNaN(parsed.getTime())) {
    return null;
  }
  return parsed.toISOString();
}
