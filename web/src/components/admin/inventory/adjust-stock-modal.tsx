"use client";

import { useEffect, useId, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  parseBffError,
  validateClientQuantity,
} from "@/components/admin/inventory/inventory-helpers";
import type {
  InventoryAdjustmentRequest,
  InventoryAdjustmentResponse,
  InventoryItem,
  ManualAdjustmentReason,
} from "@/lib/inventory/types";

type AdjustmentMode = "DELTA" | "STOCK_TAKE_COUNT" | "THRESHOLD_ONLY";

export interface AdjustStockModalProps {
  item: InventoryItem;
  onClose: () => void;
  onSessionExpired: () => void;
  onSuccess: (response: InventoryAdjustmentResponse) => void;
}

export function AdjustStockModal({
  item,
  onClose,
  onSessionExpired,
  onSuccess,
}: AdjustStockModalProps) {
  const titleId = useId();
  const reasonId = useId();
  const modeId = useId();

  const [mode, setMode] = useState<AdjustmentMode>("DELTA");
  const [reason, setReason] = useState<ManualAdjustmentReason>("RESTOCK");
  const [deltaQty, setDeltaQty] = useState("");
  const [countedQty, setCountedQty] = useState(item.on_hand_qty);
  const [threshold, setThreshold] = useState(item.low_stock_threshold);
  const [updateThreshold, setUpdateThreshold] = useState(false);
  const [note, setNote] = useState("");
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [errorDetails, setErrorDetails] = useState<string[]>([]);

  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape" && !isSubmitting) {
        onClose();
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [isSubmitting, onClose]);

  function handleModeChange(nextMode: AdjustmentMode) {
    setMode(nextMode);
    setErrorMessage(null);
    setErrorDetails([]);
    if (nextMode === "STOCK_TAKE_COUNT") {
      setReason("STOCK_TAKE");
    } else if (nextMode === "THRESHOLD_ONLY") {
      setUpdateThreshold(true);
    }
  }

  function handleReasonChange(nextReason: ManualAdjustmentReason) {
    setReason(nextReason);
    setErrorMessage(null);
    setErrorDetails([]);
    if (mode === "STOCK_TAKE_COUNT" && nextReason !== "STOCK_TAKE") {
      setMode("DELTA");
    }
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setErrorMessage(null);
    setErrorDetails([]);

    const payload: InventoryAdjustmentRequest = {};

    if (mode === "DELTA") {
      const qtyError = validateClientQuantity(deltaQty, {
        pricingUnit: item.pricing_unit,
        label: "Quantity change",
        allowNegative: true,
        mustBePositive: reason === "RESTOCK",
        mustBeNegative: reason === "DAMAGE" || reason === "EXPIRY",
      });
      if (qtyError) {
        setErrorMessage(qtyError);
        return;
      }
      const deltaMilli = Math.round(Number(deltaQty.trim()) * 1000);
      if (deltaMilli === 0) {
        setErrorMessage("Quantity change cannot be zero.");
        return;
      }
      const resultingMilli = Math.round(Number(item.on_hand_qty) * 1000) + deltaMilli;
      const reservedMilli = Math.round(Number(item.reserved_qty) * 1000);
      if (resultingMilli < 0 || resultingMilli < reservedMilli) {
        setErrorMessage(
          `Resulting on-hand stock cannot fall below reserved quantity (${item.reserved_qty}).`,
        );
        return;
      }
      payload.reason = reason;
      payload.delta_qty = deltaQty.trim();
    } else if (mode === "STOCK_TAKE_COUNT") {
      const countError = validateClientQuantity(countedQty, {
        pricingUnit: item.pricing_unit,
        label: "Counted stock quantity",
        allowNegative: false,
      });
      if (countError) {
        setErrorMessage(countError);
        return;
      }
      const countedMilli = Math.round(Number(countedQty.trim()) * 1000);
      const reservedMilli = Math.round(Number(item.reserved_qty) * 1000);
      if (countedMilli < reservedMilli) {
        setErrorMessage(
          `Counted stock quantity cannot be below reserved quantity (${item.reserved_qty}).`,
        );
        return;
      }
      payload.reason = "STOCK_TAKE";
      payload.counted_qty = countedQty.trim();
    }

    if (mode === "THRESHOLD_ONLY" || updateThreshold) {
      const thresholdError = validateClientQuantity(threshold, {
        pricingUnit: item.pricing_unit,
        label: "Low-stock threshold",
        allowNegative: false,
      });
      if (thresholdError) {
        setErrorMessage(thresholdError);
        return;
      }
      payload.low_stock_threshold = threshold.trim();
    }

    payload.expected_version = item.version;

    const trimmedNote = note.trim();
    if (trimmedNote) {
      payload.note = trimmedNote;
    }

    setIsSubmitting(true);
    try {
      const response = await fetch(`/api/admin/inventory/${item.product_id}/adjust`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });

      if (response.status === 401) {
        onSessionExpired();
        return;
      }

      if (!response.ok) {
        const parsed = await parseBffError(
          response,
          "Unable to apply stock adjustment. Please check your values.",
        );
        setErrorMessage(parsed.message);
        setErrorDetails(parsed.details);
        return;
      }

      const data = (await response.json()) as InventoryAdjustmentResponse;
      onSuccess(data);
    } catch {
      setErrorMessage("Network error while saving stock adjustment. Please try again.");
    } finally {
      setIsSubmitting(false);
    }
  }

  return (
    <div
      className="fixed inset-0 z-40 flex items-center justify-center bg-stone-950/45 p-4"
      onClick={() => {
        if (!isSubmitting) {
          onClose();
        }
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className="max-h-[90vh] w-full max-w-lg overflow-y-auto rounded-2xl border border-stone-200 bg-white p-6 shadow-xl"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-4">
          <div>
            <h2 id={titleId} className="text-lg font-bold text-stone-900">
              Adjust Stock &amp; Threshold
            </h2>
            <p className="mt-1 text-sm text-stone-600">
              {item.product_name} ({item.sku}) · Version #{item.version}
            </p>
          </div>
          <Button type="button" variant="ghost" onClick={onClose} disabled={isSubmitting}>
            Close
          </Button>
        </div>

        <dl className="mt-4 grid grid-cols-3 gap-3 rounded-xl border border-stone-200 bg-stone-50 p-3 text-xs">
          <div>
            <dt className="text-stone-500">On Hand</dt>
            <dd className="mt-0.5 font-semibold text-stone-900">{item.on_hand_qty}</dd>
          </div>
          <div>
            <dt className="text-stone-500">Reserved</dt>
            <dd className="mt-0.5 font-semibold text-stone-900">{item.reserved_qty}</dd>
          </div>
          <div>
            <dt className="text-stone-500">Available</dt>
            <dd className="mt-0.5 font-semibold text-stone-900">{item.available_qty}</dd>
          </div>
        </dl>

        <form onSubmit={handleSubmit} noValidate className="mt-5 space-y-4">
          <div className="space-y-1.5">
            <label htmlFor={modeId} className="block text-sm font-medium text-stone-900">
              Operation mode
            </label>
            <select
              id={modeId}
              value={mode}
              disabled={isSubmitting}
              onChange={(event) => handleModeChange(event.target.value as AdjustmentMode)}
              className="block min-h-11 w-full rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
            >
              <option value="DELTA">Quantity adjustment (+ / - delta)</option>
              <option value="STOCK_TAKE_COUNT">Stock-take count (set counted on-hand)</option>
              <option value="THRESHOLD_ONLY">Update low-stock threshold only</option>
            </select>
          </div>

          {mode !== "THRESHOLD_ONLY" ? (
            <div className="space-y-1.5">
              <label htmlFor={reasonId} className="block text-sm font-medium text-stone-900">
                Movement reason
              </label>
              <select
                id={reasonId}
                value={reason}
                disabled={isSubmitting || mode === "STOCK_TAKE_COUNT"}
                onChange={(event) =>
                  handleReasonChange(event.target.value as ManualAdjustmentReason)
                }
                className="block min-h-11 w-full rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 disabled:bg-stone-100"
              >
                <option value="RESTOCK">RESTOCK (+ delivery / replenishment)</option>
                <option value="STOCK_TAKE">STOCK_TAKE (physical recount)</option>
                <option value="DAMAGE">DAMAGE (- spoiled or damaged stock)</option>
                <option value="EXPIRY">EXPIRY (- expired write-off)</option>
              </select>
            </div>
          ) : null}

          {mode === "DELTA" ? (
            <Input
              id="adjust-delta-qty"
              name="delta_qty"
              type="text"
              inputMode="decimal"
              label="Quantity change (delta)"
              hint={
                item.pricing_unit === "UNIT"
                  ? "Whole numbers only for UNIT items (e.g. 12 or -2)."
                  : "Up to 3 decimal places in kg (e.g. 4.250 or -1.500)."
              }
              placeholder={reason === "DAMAGE" || reason === "EXPIRY" ? "-2" : "10"}
              value={deltaQty}
              onChange={(event) => setDeltaQty(event.target.value)}
              disabled={isSubmitting}
              required
            />
          ) : null}

          {mode === "STOCK_TAKE_COUNT" ? (
            <Input
              id="adjust-counted-qty"
              name="counted_qty"
              type="text"
              inputMode="decimal"
              label="Counted on-hand stock"
              hint={`Must be >= reserved quantity (${item.reserved_qty}).`}
              value={countedQty}
              onChange={(event) => setCountedQty(event.target.value)}
              disabled={isSubmitting}
              required
            />
          ) : null}

          {mode !== "THRESHOLD_ONLY" ? (
            <label className="flex items-center gap-2.5 text-sm text-stone-800">
              <input
                type="checkbox"
                checked={updateThreshold}
                disabled={isSubmitting}
                onChange={(event) => setUpdateThreshold(event.target.checked)}
                className="h-4 w-4 rounded border-stone-300 text-brand-600 focus:ring-brand-600"
              />
              <span>Also update low-stock threshold</span>
            </label>
          ) : null}

          {mode === "THRESHOLD_ONLY" || updateThreshold ? (
            <Input
              id="adjust-low-stock-threshold"
              name="low_stock_threshold"
              type="text"
              inputMode="decimal"
              label="Low-stock threshold"
              hint="Alert triggers when available_qty <= threshold."
              value={threshold}
              onChange={(event) => setThreshold(event.target.value)}
              disabled={isSubmitting}
              required
            />
          ) : null}

          <Input
            id="adjust-note"
            name="note"
            type="text"
            label="Audit note (optional)"
            maxLength={300}
            placeholder="e.g. Morning delivery crate #4"
            value={note}
            onChange={(event) => setNote(event.target.value)}
            disabled={isSubmitting}
          />

          {errorMessage ? (
            <div
              role="alert"
              className="rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-sm text-red-800"
            >
              <p className="font-medium">{errorMessage}</p>
              {errorDetails.length > 0 ? (
                <ul className="mt-1 list-disc pl-5 text-xs">
                  {errorDetails.map((detail, idx) => (
                    <li key={`${idx}-${detail}`}>{detail}</li>
                  ))}
                </ul>
              ) : null}
            </div>
          ) : null}

          <div className="flex flex-wrap justify-end gap-3 pt-2">
            <Button type="button" variant="secondary" onClick={onClose} disabled={isSubmitting}>
              Cancel
            </Button>
            <Button type="submit" disabled={isSubmitting}>
              {isSubmitting ? "Saving..." : "Save Adjustment"}
            </Button>
          </div>
        </form>
      </div>
    </div>
  );
}
