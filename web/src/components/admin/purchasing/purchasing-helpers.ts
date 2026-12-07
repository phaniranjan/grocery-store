import type {
  PurchaseOrderStatus,
  PurchasingApiErrorPayload,
} from "@/lib/purchasing/types";

export interface AdminCatalogueProductOption {
  id: string;
  sku: string;
  name: string;
  pricing_unit: "UNIT" | "KG";
  unit_display_label: string;
  is_active: boolean;
}

export function formatEur(rawAmount: string): string {
  const num = Number(rawAmount);
  if (!Number.isFinite(num)) {
    return `€${rawAmount}`;
  }
  const abs = Math.abs(num).toFixed(2);
  return num < 0 ? `-€${abs}` : `€${abs}`;
}

export function formatPoStatusLabel(status: PurchaseOrderStatus): string {
  switch (status) {
    case "DRAFT":
      return "Draft";
    case "SUBMITTED":
      return "Submitted";
    case "PARTIALLY_RECEIVED":
      return "Partially Received";
    case "RECEIVED":
      return "Received";
    case "CANCELLED":
      return "Cancelled";
  }
}

export function generateReceiptIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `grn-${crypto.randomUUID()}`;
  }
  return `grn-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

export async function parsePurchasingBffError(
  response: Response,
  fallbackMessage: string,
): Promise<string> {
  try {
    const payload = (await response.json()) as Partial<PurchasingApiErrorPayload>;
    const message = payload.error?.message || fallbackMessage;
    const rawDetails = Array.isArray(payload.error?.details) ? payload.error.details : [];
    const formatted = rawDetails
      .map((detail) => {
        if (detail.sku && detail.accepted_qty && detail.outstanding_qty) {
          return `${detail.sku}: accepted ${detail.accepted_qty} vs outstanding ${detail.outstanding_qty}`;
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
