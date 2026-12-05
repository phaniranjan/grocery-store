import type { BadgeTone } from "@/components/ui/badge";
import { formatSlotCutoffTime } from "@/lib/checkout/helpers";
import type { OrderDetailResponse } from "@/lib/orders/types";

const DUBLIN_TIMEZONE = "Europe/Dublin";

export const DEFAULT_ORDERS_PAGE_SIZE = 10;
export const MAX_CANCEL_REASON_LENGTH = 300;

const ORDER_STATUS_LABELS: Record<string, string> = {
  PENDING_PAYMENT: "Pending Payment",
  CONFIRMED: "Confirmed",
  PICKING: "Picking",
  PACKED: "Packed",
  OUT_FOR_DELIVERY: "Out for Delivery",
  DELIVERED: "Delivered",
  READY_FOR_COLLECTION: "Ready for Collection",
  COLLECTED: "Collected",
  CANCELLED: "Cancelled",
  PARTIALLY_REFUNDED: "Partially Refunded",
};

const PAYMENT_STATUS_LABELS: Record<string, string> = {
  REQUIRES_PAYMENT: "Payment Required",
  AUTHORIZED: "Authorized",
  SUCCEEDED: "Paid",
  FAILED: "Failed",
  CANCELLED: "Cancelled",
  PARTIALLY_REFUNDED: "Partially Refunded",
  REFUNDED: "Refunded",
};

const FULFILMENT_SUBSTATUS_LABELS: Record<string, string> = {
  PENDING: "Scheduled",
  STAGING: "Preparing Order",
  READY: "Ready for Pickup",
  OUT_FOR_DELIVERY: "Out for Delivery",
  DELIVERED: "Delivered",
  COLLECTED: "Collected",
  FAILED: "Delivery Failed",
};

const PICK_STATUS_LABELS: Record<string, string> = {
  PENDING: "Awaiting Pick",
  PICKED: "Picked",
  SUBSTITUTED: "Substituted",
  OUT_OF_STOCK: "Out of Stock",
};

export function formatOrderStatusLabel(status: string): string {
  return ORDER_STATUS_LABELS[status] ?? status.replaceAll("_", " ");
}

export function getOrderStatusTone(status: string): BadgeTone {
  switch (status) {
    case "CONFIRMED":
    case "DELIVERED":
    case "READY_FOR_COLLECTION":
    case "COLLECTED":
      return "brand";
    case "PENDING_PAYMENT":
    case "PICKING":
    case "PACKED":
    case "OUT_FOR_DELIVERY":
    case "PARTIALLY_REFUNDED":
      return "amber";
    case "CANCELLED":
      return "red";
    default:
      return "neutral";
  }
}

export function formatPaymentStatusLabel(status: string): string {
  return PAYMENT_STATUS_LABELS[status] ?? status.replaceAll("_", " ");
}

export function getPaymentStatusTone(status: string): BadgeTone {
  switch (status) {
    case "SUCCEEDED":
    case "AUTHORIZED":
      return "brand";
    case "REQUIRES_PAYMENT":
    case "PARTIALLY_REFUNDED":
      return "amber";
    case "FAILED":
    case "CANCELLED":
      return "red";
    default:
      return "neutral";
  }
}

export function formatFulfilmentLabel(fulfilmentType: string): string {
  return fulfilmentType === "COLLECTION" ? "Click & Collect" : "Home Delivery";
}

export function formatFulfilmentSubstatusLabel(status: string): string {
  return FULFILMENT_SUBSTATUS_LABELS[status] ?? status.replaceAll("_", " ");
}

export function getFulfilmentSubstatusTone(status: string): BadgeTone {
  switch (status) {
    case "DELIVERED":
    case "COLLECTED":
    case "READY":
      return "brand";
    case "FAILED":
      return "red";
    case "OUT_FOR_DELIVERY":
    case "STAGING":
      return "amber";
    default:
      return "neutral";
  }
}

export function formatPickStatusLabel(status: string): string {
  return PICK_STATUS_LABELS[status] ?? status.replaceAll("_", " ");
}

export function getPickStatusTone(status: string): BadgeTone {
  switch (status) {
    case "PICKED":
      return "brand";
    case "SUBSTITUTED":
      return "amber";
    case "OUT_OF_STOCK":
      return "red";
    default:
      return "neutral";
  }
}

export function formatSubstitutionPrefLabel(pref: string): string {
  return pref === "NO_SUBSTITUTIONS" ? "No substitutions" : "Allow similar item";
}

export function formatOrderDateTime(isoString: string | null | undefined): string {
  if (!isoString) {
    return "—";
  }
  const parsed = new Date(isoString);
  if (Number.isNaN(parsed.getTime())) {
    return isoString;
  }
  return new Intl.DateTimeFormat("en-IE", {
    timeZone: DUBLIN_TIMEZONE,
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(parsed);
}

export function formatOrderQuantity(qtyValue: string, pricingUnit: string): string {
  const numeric = Number(qtyValue);
  if (!Number.isFinite(numeric)) {
    return pricingUnit === "KG" ? `${qtyValue} kg` : qtyValue;
  }
  if (pricingUnit === "KG") {
    return `${numeric.toFixed(3).replace(/\.?0+$/, (match) => (match.startsWith(".") ? "" : match))} kg`;
  }
  return Number.isInteger(numeric) ? String(numeric) : String(numeric);
}

export type CancellationReasonCode =
  | "ALLOWED"
  | "CUTOFF_PASSED"
  | "SLOT_MISSING"
  | "ALREADY_CANCELLED"
  | "STATUS_LOCKED";

export interface CancellationEligibility {
  canCancel: boolean;
  reasonCode: CancellationReasonCode;
  cutoffFormatted: string | null;
}

export function getCancellationState(
  order: Pick<OrderDetailResponse, "status" | "slot">,
  nowMs: number = Date.now(),
): CancellationEligibility {
  const cutoffFormatted = order.slot?.cutoff_at
    ? formatSlotCutoffTime(order.slot.cutoff_at)
    : null;

  if (order.status === "CANCELLED") {
    return { canCancel: false, reasonCode: "ALREADY_CANCELLED", cutoffFormatted };
  }

  if (order.status !== "CONFIRMED") {
    return { canCancel: false, reasonCode: "STATUS_LOCKED", cutoffFormatted };
  }

  if (!order.slot?.cutoff_at) {
    return { canCancel: false, reasonCode: "SLOT_MISSING", cutoffFormatted: null };
  }

  const cutoffMs = Date.parse(order.slot.cutoff_at);
  if (Number.isNaN(cutoffMs) || nowMs >= cutoffMs) {
    return { canCancel: false, reasonCode: "CUTOFF_PASSED", cutoffFormatted };
  }

  return { canCancel: true, reasonCode: "ALLOWED", cutoffFormatted };
}

export function canCustomerCancelOrder(
  order: Pick<OrderDetailResponse, "status" | "slot">,
  nowMs: number = Date.now(),
): boolean {
  return getCancellationState(order, nowMs).canCancel;
}

export async function readOrderBffErrorMessage(
  response: Response,
  fallback: string,
): Promise<string> {
  try {
    const payload = (await response.json()) as { error?: { message?: string } };
    if (payload.error?.message) {
      return payload.error.message;
    }
  } catch {
    // Fall through to default message
  }
  return fallback;
}
