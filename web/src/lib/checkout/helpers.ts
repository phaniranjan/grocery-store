import type { FulfilmentType } from "@/lib/checkout/types";
import type { SlotResponse } from "@/lib/slots/types";

const DUBLIN_TIMEZONE = "Europe/Dublin";

export function formatIsoDateDublin(date: Date): string {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: DUBLIN_TIMEZONE,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(date);

  const year = parts.find((p) => p.type === "year")?.value ?? "2026";
  const month = parts.find((p) => p.type === "month")?.value ?? "01";
  const day = parts.find((p) => p.type === "day")?.value ?? "01";
  return `${year}-${month}-${day}`;
}

export function getDefaultSlotDateWindow(now: Date = new Date()): { from: string; to: string } {
  const from = formatIsoDateDublin(now);
  const end = new Date(now.getTime() + 6 * 24 * 60 * 60 * 1000);
  const to = formatIsoDateDublin(end);
  return { from, to };
}

export function formatSlotDateHeading(isoDate: string): string {
  const parsed = new Date(`${isoDate}T12:00:00Z`);
  if (Number.isNaN(parsed.getTime())) {
    return isoDate;
  }
  return new Intl.DateTimeFormat("en-IE", {
    timeZone: "UTC",
    weekday: "short",
    day: "numeric",
    month: "short",
  }).format(parsed);
}

export function formatSlotTimeWindow(startsAtIso: string, endsAtIso: string): string {
  const start = new Date(startsAtIso);
  const end = new Date(endsAtIso);
  if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime())) {
    return `${startsAtIso} – ${endsAtIso}`;
  }
  const formatter = new Intl.DateTimeFormat("en-IE", {
    timeZone: DUBLIN_TIMEZONE,
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
  return `${formatter.format(start)}–${formatter.format(end)}`;
}

export function formatSlotCutoffTime(cutoffAtIso: string): string {
  const parsed = new Date(cutoffAtIso);
  if (Number.isNaN(parsed.getTime())) {
    return cutoffAtIso;
  }
  return new Intl.DateTimeFormat("en-IE", {
    timeZone: DUBLIN_TIMEZONE,
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(parsed);
}

export function groupSlotsByDate(
  slots: SlotResponse[],
): Array<{ date: string; heading: string; slots: SlotResponse[] }> {
  const groups = new Map<string, SlotResponse[]>();
  const sorted = [...slots].sort((a, b) => a.starts_at.localeCompare(b.starts_at));

  for (const slot of sorted) {
    const existing = groups.get(slot.slot_date);
    if (existing) {
      existing.push(slot);
    } else {
      groups.set(slot.slot_date, [slot]);
    }
  }

  return Array.from(groups.entries()).map(([date, entries]) => ({
    date,
    heading: formatSlotDateHeading(date),
    slots: entries,
  }));
}

export function isSlotSelectable(slot: SlotResponse): boolean {
  return slot.is_open && !slot.is_blocked && slot.remaining_capacity > 0;
}

export function buildCheckoutAttemptFingerprint(params: {
  cartUpdatedAt: string | null | undefined;
  subtotalInclVat: string;
  fulfilmentType: FulfilmentType;
  slotId: string;
  addressId: string | null;
  promoCode: string | null;
  loyaltyPointsToRedeem?: number;
  customerNotes: string;
}): string {
  return JSON.stringify([
    params.cartUpdatedAt ?? "",
    params.subtotalInclVat,
    params.fulfilmentType,
    params.slotId,
    params.fulfilmentType === "DELIVERY" ? params.addressId ?? "" : "",
    params.promoCode ?? "",
    params.loyaltyPointsToRedeem ?? 0,
    params.customerNotes.trim(),
  ]);
}

export function createCheckoutIdempotencyKey(): string {
  if (typeof globalThis.crypto !== "undefined" && typeof globalThis.crypto.randomUUID === "function") {
    return `chk_${globalThis.crypto.randomUUID()}`;
  }
  return `chk_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 12)}`;
}
