"use client";

import { useCallback, useEffect, useId, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { parseBffError } from "@/components/admin/inventory/inventory-helpers";
import type {
  InventoryItem,
  InventoryMovement,
  InventoryMovementListResponse,
  InventoryMovementReason,
} from "@/lib/inventory/types";

const PAGE_SIZE = 10;

export interface MovementHistoryModalProps {
  item: InventoryItem;
  onClose: () => void;
  onSessionExpired: () => void;
}

export function MovementHistoryModal({
  item,
  onClose,
  onSessionExpired,
}: MovementHistoryModalProps) {
  const titleId = useId();
  const reasonFilterId = useId();

  const [reasonFilter, setReasonFilter] = useState<"" | InventoryMovementReason>("");
  const [offset, setOffset] = useState(0);
  const [movements, setMovements] = useState<InventoryMovement[]>([]);
  const [total, setTotal] = useState(0);
  const [isLoading, setIsLoading] = useState(true);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const loadMovements = useCallback(async () => {
    setIsLoading(true);
    setErrorMessage(null);
    try {
      const params = new URLSearchParams({
        limit: String(PAGE_SIZE),
        offset: String(offset),
      });
      if (reasonFilter) {
        params.set("reason", reasonFilter);
      }

      const response = await fetch(
        `/api/admin/inventory/${item.product_id}/movements?${params.toString()}`,
        {
          method: "GET",
          credentials: "same-origin",
        },
      );

      if (response.status === 401) {
        onSessionExpired();
        return;
      }

      if (!response.ok) {
        const parsed = await parseBffError(response, "Unable to load movement history.");
        setErrorMessage(parsed.message);
        return;
      }

      const data = (await response.json()) as InventoryMovementListResponse;
      setMovements(data.items);
      setTotal(data.total);
    } catch {
      setErrorMessage("Network error while loading stock movements.");
    } finally {
      setIsLoading(false);
    }
  }, [item.product_id, offset, onSessionExpired, reasonFilter]);

  useEffect(() => {
    void loadMovements();
  }, [loadMovements]);

  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") {
        onClose();
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [onClose]);

  const hasPrev = offset > 0;
  const hasNext = offset + movements.length < total;

  return (
    <div
      className="fixed inset-0 z-40 flex items-center justify-center bg-stone-950/45 p-4"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className="max-h-[90vh] w-full max-w-3xl overflow-y-auto rounded-2xl border border-stone-200 bg-white p-6 shadow-xl"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <h2 id={titleId} className="text-lg font-bold text-stone-900">
              Stock Movement Ledger
            </h2>
            <p className="mt-1 text-sm text-stone-600">
              {item.product_name} ({item.sku}) · Current on-hand: {item.on_hand_qty}
            </p>
          </div>
          <Button type="button" variant="ghost" onClick={onClose}>
            Close
          </Button>
        </div>

        <div className="mt-4 flex flex-wrap items-end justify-between gap-3">
          <div className="space-y-1.5">
            <label htmlFor={reasonFilterId} className="block text-xs font-medium text-stone-700">
              Filter by reason
            </label>
            <select
              id={reasonFilterId}
              value={reasonFilter}
              onChange={(event) => {
                setReasonFilter(event.target.value as "" | InventoryMovementReason);
                setOffset(0);
              }}
              className="min-h-10 rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
            >
              <option value="">All reasons</option>
              <option value="RESTOCK">RESTOCK</option>
              <option value="STOCK_TAKE">STOCK_TAKE</option>
              <option value="DAMAGE">DAMAGE</option>
              <option value="EXPIRY">EXPIRY</option>
              <option value="ORDER_COMMIT">ORDER_COMMIT</option>
              <option value="ORDER_CANCEL">ORDER_CANCEL</option>
            </select>
          </div>
          <p className="text-xs text-stone-600">
            {total} total {total === 1 ? "movement" : "movements"}
          </p>
        </div>

        {errorMessage ? (
          <div
            role="alert"
            className="mt-4 rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-sm text-red-800"
          >
            {errorMessage}
          </div>
        ) : null}

        <div className="mt-4 overflow-x-auto rounded-xl border border-stone-200">
          <table className="w-full border-collapse text-left text-sm">
            <thead className="bg-stone-50 text-xs font-semibold uppercase tracking-wide text-stone-600">
              <tr>
                <th scope="col" className="px-3.5 py-2.5">
                  Timestamp
                </th>
                <th scope="col" className="px-3.5 py-2.5">
                  Reason
                </th>
                <th scope="col" className="px-3.5 py-2.5 text-right">
                  Delta
                </th>
                <th scope="col" className="px-3.5 py-2.5">
                  Reference
                </th>
                <th scope="col" className="px-3.5 py-2.5">
                  Note
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-stone-200">
              {isLoading ? (
                <tr>
                  <td colSpan={5} className="px-3.5 py-6 text-center text-stone-500">
                    Loading movement ledger...
                  </td>
                </tr>
              ) : movements.length === 0 ? (
                <tr>
                  <td colSpan={5} className="px-3.5 py-6 text-center text-stone-500">
                    No inventory movements recorded for this selection.
                  </td>
                </tr>
              ) : (
                movements.map((movement) => {
                  const deltaNum = Number(movement.delta_qty);
                  const formattedDelta =
                    deltaNum > 0 ? `+${movement.delta_qty}` : movement.delta_qty;
                  return (
                    <tr key={movement.id} className="hover:bg-stone-50/70">
                      <td className="whitespace-nowrap px-3.5 py-2.5 text-xs text-stone-600">
                        {new Date(movement.created_at).toLocaleString()}
                      </td>
                      <td className="px-3.5 py-2.5">
                        <Badge tone={deltaNum >= 0 ? "brand" : "amber"}>{movement.reason}</Badge>
                      </td>
                      <td
                        className={
                          deltaNum > 0
                            ? "whitespace-nowrap px-3.5 py-2.5 text-right font-mono font-semibold text-brand-800"
                            : deltaNum < 0
                              ? "whitespace-nowrap px-3.5 py-2.5 text-right font-mono font-semibold text-red-700"
                              : "whitespace-nowrap px-3.5 py-2.5 text-right font-mono text-stone-600"
                        }
                      >
                        {formattedDelta}
                      </td>
                      <td className="whitespace-nowrap px-3.5 py-2.5 font-mono text-xs text-stone-600">
                        {movement.reference_id ? (
                          <span title={movement.reference_id}>
                            #{movement.reference_id.slice(0, 8)}
                          </span>
                        ) : (
                          <span>Manual</span>
                        )}
                        <span className="ml-1.5 font-sans text-stone-400">
                          · {movement.actor_user_id ? "Staff" : "System"}
                        </span>
                      </td>
                      <td className="px-3.5 py-2.5 text-stone-700">
                        {movement.note || <span className="text-stone-400">—</span>}
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>

        <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
          <div className="flex gap-2">
            <Button
              type="button"
              variant="secondary"
              disabled={!hasPrev || isLoading}
              onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
            >
              Previous
            </Button>
            <Button
              type="button"
              variant="secondary"
              disabled={!hasNext || isLoading}
              onClick={() => setOffset(offset + PAGE_SIZE)}
            >
              Next
            </Button>
          </div>
          <Button type="button" variant="primary" onClick={onClose}>
            Done
          </Button>
        </div>
      </div>
    </div>
  );
}
