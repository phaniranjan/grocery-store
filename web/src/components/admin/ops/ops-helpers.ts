import type { BadgeTone } from "@/components/ui/badge";
import type {
  CollectionFulfilmentStatus,
  DeliveryFulfilmentStatus,
  FulfilmentType,
  OpsApiErrorPayload,
  OrderSlotSummaryResponse,
  OrderStatus,
  PaymentStatus,
  PickStatus,
} from "@/lib/ops/types";

export function formatEur(rawAmount: string): string {
  const num = Number(rawAmount);
  if (!Number.isFinite(num)) {
    return `€${rawAmount}`;
  }
  const abs = Math.abs(num).toFixed(2);
  return num < 0 ? `-€${abs}` : `€${abs}`;
}

export function formatDateTimeDublin(iso: string | null | undefined): string {
  if (!iso) {
    return "—";
  }
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) {
    return iso;
  }
  return new Intl.DateTimeFormat("en-IE", {
    dateStyle: "medium",
    timeStyle: "short",
    timeZone: "Europe/Dublin",
  }).format(parsed);
}

export function formatSlotWindow(
  slot: Pick<OrderSlotSummaryResponse, "slot_date" | "starts_at" | "ends_at"> | null | undefined,
): string {
  if (!slot) {
    return "Slot unavailable";
  }
  const start = new Date(slot.starts_at);
  const end = new Date(slot.ends_at);
  if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime())) {
    return slot.slot_date;
  }
  const timeFmt = new Intl.DateTimeFormat("en-IE", {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
    timeZone: "Europe/Dublin",
  });
  return `${slot.slot_date} ${timeFmt.format(start)}–${timeFmt.format(end)}`;
}

export function formatFulfilmentTypeLabel(type: FulfilmentType): string {
  return type === "DELIVERY" ? "Home Delivery" : "Click & Collect";
}

export function formatOrderStatusLabel(status: OrderStatus): string {
  switch (status) {
    case "PENDING_PAYMENT":
      return "Pending Payment";
    case "CONFIRMED":
      return "Confirmed";
    case "PICKING":
      return "Picking";
    case "PACKED":
      return "Packed";
    case "OUT_FOR_DELIVERY":
      return "Out for Delivery";
    case "READY_FOR_COLLECTION":
      return "Ready for Collection";
    case "DELIVERED":
      return "Delivered";
    case "COLLECTED":
      return "Collected";
    case "PARTIALLY_REFUNDED":
      return "Partially Refunded";
    case "CANCELLED":
      return "Cancelled";
  }
}

export function orderStatusBadgeTone(status: OrderStatus): BadgeTone {
  switch (status) {
    case "CONFIRMED":
    case "PACKED":
    case "DELIVERED":
    case "COLLECTED":
      return "brand";
    case "PICKING":
    case "OUT_FOR_DELIVERY":
    case "READY_FOR_COLLECTION":
    case "PARTIALLY_REFUNDED":
      return "amber";
    case "CANCELLED":
      return "red";
    case "PENDING_PAYMENT":
    default:
      return "neutral";
  }
}

export function formatPickStatusLabel(status: PickStatus): string {
  switch (status) {
    case "PENDING":
      return "Pending Pick";
    case "PICKED":
      return "Picked";
    case "OUT_OF_STOCK":
      return "Out of Stock";
    case "SUBSTITUTED":
      return "Substituted";
  }
}

export function pickStatusBadgeTone(status: PickStatus): BadgeTone {
  switch (status) {
    case "PICKED":
      return "brand";
    case "SUBSTITUTED":
      return "amber";
    case "OUT_OF_STOCK":
      return "red";
    case "PENDING":
    default:
      return "neutral";
  }
}

export function formatPaymentStatusLabel(status: PaymentStatus): string {
  return status
    .toLowerCase()
    .split("_")
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

export function paymentStatusBadgeTone(status: PaymentStatus): BadgeTone {
  switch (status) {
    case "SUCCEEDED":
    case "AUTHORIZED":
      return "brand";
    case "PARTIALLY_REFUNDED":
    case "REQUIRES_PAYMENT":
      return "amber";
    case "FAILED":
    case "CANCELLED":
    case "REFUNDED":
      return "red";
    default:
      return "neutral";
  }
}

export function formatDeliveryStatusLabel(status: DeliveryFulfilmentStatus): string {
  switch (status) {
    case "PENDING":
      return "Awaiting Dispatch";
    case "OUT_FOR_DELIVERY":
      return "Out for Delivery";
    case "DELIVERED":
      return "Delivered";
    case "FAILED":
      return "Delivery Failed";
  }
}

export function deliveryStatusBadgeTone(status: DeliveryFulfilmentStatus): BadgeTone {
  switch (status) {
    case "DELIVERED":
      return "brand";
    case "OUT_FOR_DELIVERY":
      return "amber";
    case "FAILED":
      return "red";
    case "PENDING":
    default:
      return "neutral";
  }
}

export function formatCollectionStatusLabel(status: CollectionFulfilmentStatus): string {
  switch (status) {
    case "STAGING":
      return "Staging";
    case "READY":
      return "Ready for Pickup";
    case "COLLECTED":
      return "Collected";
  }
}

export function collectionStatusBadgeTone(status: CollectionFulfilmentStatus): BadgeTone {
  switch (status) {
    case "COLLECTED":
      return "brand";
    case "READY":
      return "amber";
    case "STAGING":
    default:
      return "neutral";
  }
}

export async function parseOpsBffError(
  response: Response,
  fallbackMessage: string,
): Promise<string> {
  try {
    const payload = (await response.json()) as Partial<OpsApiErrorPayload>;
    const message = payload.error?.message || fallbackMessage;
    const rawDetails = Array.isArray(payload.error?.details) ? payload.error.details : [];
    const formatted = rawDetails
      .map((detail) => {
        if (detail.sku && detail.requested_qty && detail.available_qty) {
          return `${detail.sku}: requested ${detail.requested_qty} vs available ${detail.available_qty}`;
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
