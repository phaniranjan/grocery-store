"use client";

import { Badge } from "@/components/ui/badge";
import {
  formatSlotCutoffTime,
  formatSlotTimeWindow,
  groupSlotsByDate,
  isSlotSelectable,
} from "@/lib/checkout/helpers";
import type { FulfilmentType } from "@/lib/checkout/types";
import type { SlotResponse } from "@/lib/slots/types";
import { cn } from "@/lib/cn";

export interface CheckoutSlotPickerProps {
  fulfilmentType: FulfilmentType;
  slots: SlotResponse[];
  isLoading: boolean;
  errorMessage: string | null;
  selectedSlotId: string;
  onSelectSlot: (slotId: string) => void;
  onRetry: () => void;
}

export function CheckoutSlotPicker({
  fulfilmentType,
  slots,
  isLoading,
  errorMessage,
  selectedSlotId,
  onSelectSlot,
  onRetry,
}: CheckoutSlotPickerProps) {
  const grouped = groupSlotsByDate(slots);
  const modeLabel = fulfilmentType === "DELIVERY" ? "delivery" : "collection";

  if (isLoading) {
    return (
      <div className="rounded-xl border border-stone-200 bg-stone-50 px-4 py-6 text-center text-xs font-medium text-stone-600">
        Loading upcoming {modeLabel} windows...
      </div>
    );
  }

  if (errorMessage) {
    return (
      <div
        role="alert"
        className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-800"
      >
        <span>{errorMessage}</span>
        <button
          type="button"
          onClick={onRetry}
          className="rounded-md border border-red-300 bg-white px-3 py-1 font-semibold text-red-900 hover:bg-red-100"
        >
          Retry
        </button>
      </div>
    );
  }

  if (grouped.length === 0) {
    return (
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-stone-200 bg-stone-50 px-4 py-5 text-xs text-stone-600">
        <span>No open {modeLabel} slots are available in the upcoming 7-day window.</span>
        <button
          type="button"
          onClick={onRetry}
          className="rounded-md border border-stone-300 bg-white px-3 py-1.5 font-semibold text-stone-900 hover:bg-stone-100"
        >
          Refresh Slots
        </button>
      </div>
    );
  }

  return (
    <div role="radiogroup" aria-label={`Available ${modeLabel} slots`} className="space-y-4">
      {grouped.map((group) => (
        <div key={group.date} className="space-y-2">
          <h3 className="text-xs font-bold uppercase tracking-wide text-stone-600">
            {group.heading}
          </h3>
          <div className="grid gap-2.5 sm:grid-cols-2">
            {group.slots.map((slot) => {
              const selectable = isSlotSelectable(slot);
              const selected = selectedSlotId === slot.id;
              const statusLabel = slot.is_blocked
                ? "Unavailable"
                : !slot.is_open || slot.remaining_capacity <= 0
                  ? "Full"
                  : `${slot.remaining_capacity} left`;

              return (
                <button
                  key={slot.id}
                  type="button"
                  role="radio"
                  aria-checked={selected}
                  disabled={!selectable}
                  onClick={() => onSelectSlot(slot.id)}
                  className={cn(
                    "flex flex-col items-start gap-1.5 rounded-xl border px-3.5 py-3 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-1",
                    selected
                      ? "border-brand-600 bg-brand-50/70 ring-1 ring-brand-600"
                      : selectable
                        ? "border-stone-200 bg-white hover:border-stone-300 hover:bg-stone-50"
                        : "cursor-not-allowed border-stone-200 bg-stone-100/80 opacity-60",
                  )}
                >
                  <div className="flex w-full items-center justify-between gap-2">
                    <span className="text-sm font-bold text-stone-900">
                      {formatSlotTimeWindow(slot.starts_at, slot.ends_at)}
                    </span>
                    <Badge tone={selectable ? (slot.remaining_capacity <= 2 ? "amber" : "brand") : "neutral"}>
                      {statusLabel}
                    </Badge>
                  </div>
                  <span className="text-[11px] text-stone-500">
                    Cutoff {formatSlotCutoffTime(slot.cutoff_at)}
                  </span>
                </button>
              );
            })}
          </div>
        </div>
      ))}
    </div>
  );
}
