"use client";

import { useEffect, useState, type FormEvent } from "react";
import {
  formatEur,
  formatPoStatusLabel,
  generateReceiptIdempotencyKey,
  parsePurchasingBffError,
} from "@/components/admin/purchasing/purchasing-helpers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type {
  GoodsReceiptResultResponse,
  PurchaseOrderDetailResponse,
  PurchaseOrderStatus,
} from "@/lib/purchasing/types";

interface ReceiptDraftRow {
  accepted: string;
  damaged: string;
  rejected: string;
  note: string;
}

export interface PurchaseOrderDetailPanelProps {
  po: PurchaseOrderDetailResponse;
  onPoUpdated: (updated: PurchaseOrderDetailResponse) => Promise<void> | void;
  onSessionExpired: () => void;
}

function PoStatusBadge({ status }: { status: PurchaseOrderStatus }) {
  if (status === "RECEIVED") {
    return <Badge tone="brand">{formatPoStatusLabel(status)}</Badge>;
  }
  if (status === "CANCELLED") {
    return <Badge className="border-red-200 bg-red-50 text-red-900">Cancelled</Badge>;
  }
  if (status === "PARTIALLY_RECEIVED" || status === "SUBMITTED") {
    return <Badge tone="amber">{formatPoStatusLabel(status)}</Badge>;
  }
  return <Badge tone="neutral">{formatPoStatusLabel(status)}</Badge>;
}

export function PurchaseOrderDetailPanel({
  po,
  onPoUpdated,
  onSessionExpired,
}: PurchaseOrderDetailPanelProps) {
  // Draft qty edits
  const [draftQtys, setDraftQtys] = useState<Record<string, string>>({});
  const [draftNotes, setDraftNotes] = useState(po.notes ?? "");

  // Receiving form state
  const [showReceiveForm, setShowReceiveForm] = useState(false);
  const [receiptIdempotencyKey, setReceiptIdempotencyKey] = useState<string>(() =>
    generateReceiptIdempotencyKey(),
  );
  const [receiptNotes, setReceiptNotes] = useState("");
  const [receiptRows, setReceiptRows] = useState<Record<string, ReceiptDraftRow>>({});

  // Close short / Cancel forms
  const [showCloseShortForm, setShowCloseShortForm] = useState(false);
  const [closeShortReason, setCloseShortReason] = useState("");
  const [showCancelForm, setShowCancelForm] = useState(false);
  const [cancelReason, setCancelReason] = useState("");

  const [isBusy, setIsBusy] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);

  useEffect(() => {
    setDraftNotes(po.notes ?? "");
    const nextDraft: Record<string, string> = {};
    const nextReceipt: Record<string, ReceiptDraftRow> = {};
    for (const line of po.items) {
      nextDraft[line.id] = line.ordered_qty;
      nextReceipt[line.id] = {
        accepted: line.outstanding_qty,
        damaged: "0",
        rejected: "0",
        note: "",
      };
    }
    setDraftQtys(nextDraft);
    setReceiptRows(nextReceipt);
    setShowReceiveForm(false);
    setShowCloseShortForm(false);
    setShowCancelForm(false);
    setErrorMessage(null);
  }, [po.id, po.version, po.notes, po.items]);

  async function handleSaveDraft(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setErrorMessage(null);
    setStatusMessage(null);
    setIsBusy(true);
    try {
      const response = await fetch(`/api/admin/purchasing/purchase-orders/${po.id}`, {
        method: "PATCH",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          notes: draftNotes.trim() || null,
          items: po.items.map((item) => ({
            product_id: item.product_id,
            ordered_qty: draftQtys[item.id] ?? item.ordered_qty,
            unit_cost_excl_vat_override: item.unit_cost_excl_vat_snapshot,
          })),
        }),
      });
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        setErrorMessage(
          await parsePurchasingBffError(response, "Unable to update draft purchase order."),
        );
        return;
      }
      const updated = (await response.json()) as PurchaseOrderDetailResponse;
      setStatusMessage(`Saved changes to draft ${updated.po_number}.`);
      await onPoUpdated(updated);
    } catch {
      setErrorMessage("Network error while saving draft purchase order.");
    } finally {
      setIsBusy(false);
    }
  }

  async function handleSubmitPo() {
    setErrorMessage(null);
    setStatusMessage(null);
    setIsBusy(true);
    try {
      const response = await fetch(`/api/admin/purchasing/purchase-orders/${po.id}/submit`, {
        method: "POST",
        credentials: "same-origin",
      });
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        setErrorMessage(await parsePurchasingBffError(response, "Unable to submit purchase order."));
        return;
      }
      const updated = (await response.json()) as PurchaseOrderDetailResponse;
      setStatusMessage(`Submitted ${updated.po_number} to ${updated.supplier_name}.`);
      await onPoUpdated(updated);
    } catch {
      setErrorMessage("Network error while submitting purchase order.");
    } finally {
      setIsBusy(false);
    }
  }

  async function handleCancelPo(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setErrorMessage(null);
    setStatusMessage(null);
    setIsBusy(true);
    try {
      const response = await fetch(`/api/admin/purchasing/purchase-orders/${po.id}/cancel`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reason: cancelReason.trim() }),
      });
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        setErrorMessage(await parsePurchasingBffError(response, "Unable to cancel purchase order."));
        return;
      }
      const updated = (await response.json()) as PurchaseOrderDetailResponse;
      setCancelReason("");
      setShowCancelForm(false);
      setStatusMessage(`Cancelled ${updated.po_number}.`);
      await onPoUpdated(updated);
    } catch {
      setErrorMessage("Network error while cancelling purchase order.");
    } finally {
      setIsBusy(false);
    }
  }

  async function handleRecordReceipt(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setErrorMessage(null);
    setStatusMessage(null);

    const itemsPayload = po.items
      .filter((line) => Number(line.outstanding_qty) > 0)
      .map((line) => {
        const draft = receiptRows[line.id] ?? {
          accepted: "0",
          damaged: "0",
          rejected: "0",
          note: "",
        };
        return {
          purchase_order_item_id: line.id,
          accepted_qty: draft.accepted.trim() || "0",
          damaged_qty: draft.damaged.trim() || "0",
          rejected_qty: draft.rejected.trim() || "0",
          note: draft.note.trim() || null,
        };
      })
      .filter(
        (entry) =>
          Number(entry.accepted_qty) > 0 ||
          Number(entry.damaged_qty) > 0 ||
          Number(entry.rejected_qty) > 0,
      );

    if (itemsPayload.length === 0) {
      setErrorMessage("Enter an accepted, damaged, or rejected quantity > 0 on at least one line.");
      return;
    }

    setIsBusy(true);
    try {
      const response = await fetch(`/api/admin/purchasing/purchase-orders/${po.id}/receive`, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "Idempotency-Key": receiptIdempotencyKey,
        },
        body: JSON.stringify({
          notes: receiptNotes.trim() || null,
          items: itemsPayload,
        }),
      });
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        setErrorMessage(await parsePurchasingBffError(response, "Unable to record goods receipt."));
        return;
      }
      const result = (await response.json()) as GoodsReceiptResultResponse;
      setReceiptNotes("");
      setShowReceiveForm(false);
      setReceiptIdempotencyKey(generateReceiptIdempotencyKey());
      setStatusMessage(
        result.replayed
          ? `Idempotent replay for ${result.receipt.receipt_number}: no duplicate stock added.`
          : `Recorded ${result.receipt.receipt_number} on ${result.purchase_order.po_number} (${formatPoStatusLabel(result.purchase_order.status)}).`,
      );
      await onPoUpdated(result.purchase_order);
    } catch {
      setErrorMessage("Network error while recording goods receipt.");
    } finally {
      setIsBusy(false);
    }
  }

  async function handleCloseShort(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setErrorMessage(null);
    setStatusMessage(null);
    setIsBusy(true);
    try {
      const response = await fetch(`/api/admin/purchasing/purchase-orders/${po.id}/close-short`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reason: closeShortReason.trim() }),
      });
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        setErrorMessage(
          await parsePurchasingBffError(response, "Unable to close purchase order short."),
        );
        return;
      }
      const updated = (await response.json()) as PurchaseOrderDetailResponse;
      setCloseShortReason("");
      setShowCloseShortForm(false);
      setStatusMessage(
        `Closed outstanding quantities short on ${updated.po_number}. Status is now Received.`,
      );
      await onPoUpdated(updated);
    } catch {
      setErrorMessage("Network error while closing purchase order short.");
    } finally {
      setIsBusy(false);
    }
  }

  const canReceive = po.status === "SUBMITTED" || po.status === "PARTIALLY_RECEIVED";
  const canCloseShort = po.status === "PARTIALLY_RECEIVED";
  const canCancel = po.status === "DRAFT" || po.status === "SUBMITTED";

  return (
    <Card className="space-y-5 p-5">
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-stone-200 pb-4">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-lg font-bold text-stone-900 font-mono">{po.po_number}</h2>
            <PoStatusBadge status={po.status} />
          </div>
          <p className="mt-1 text-xs text-stone-600">
            Supplier: <span className="font-semibold text-stone-800">{po.supplier_name}</span> (
            <span className="font-mono">{po.supplier_code}</span>) · Ordered Total:{" "}
            <span className="font-mono font-semibold">
              {formatEur(po.total_ordered_cost_excl_vat)}
            </span>{" "}
            excl. VAT
          </p>
        </div>

        <div className="flex flex-wrap gap-2">
          {po.status === "DRAFT" ? (
            <Button type="button" disabled={isBusy} onClick={() => void handleSubmitPo()}>
              Submit PO
            </Button>
          ) : null}
          {canReceive ? (
            <Button
              type="button"
              disabled={isBusy}
              onClick={() => {
                setReceiptIdempotencyKey(generateReceiptIdempotencyKey());
                setShowReceiveForm((prev) => !prev);
                setShowCloseShortForm(false);
              }}
            >
              {showReceiveForm ? "Hide Receiving Form" : "Record Goods Receipt"}
            </Button>
          ) : null}
          {canCloseShort ? (
            <Button
              type="button"
              variant="secondary"
              disabled={isBusy}
              onClick={() => {
                setShowCloseShortForm((prev) => !prev);
                setShowReceiveForm(false);
              }}
            >
              Close Short
            </Button>
          ) : null}
          {canCancel ? (
            <Button
              type="button"
              variant="ghost"
              disabled={isBusy}
              onClick={() => setShowCancelForm((prev) => !prev)}
            >
              Cancel PO
            </Button>
          ) : null}
        </div>
      </div>

      {errorMessage ? (
        <div
          role="alert"
          className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800"
        >
          {errorMessage}
        </div>
      ) : null}

      {statusMessage ? (
        <div
          role="status"
          className="rounded-lg border border-brand-200 bg-brand-50 px-4 py-3 text-sm text-brand-900"
        >
          {statusMessage}
        </div>
      ) : null}

      {po.closed_short_at ? (
        <div className="rounded-lg border border-stone-200 bg-stone-50 px-4 py-3 text-xs text-stone-700">
          <strong>Closed Short:</strong> {po.total_short_closed_qty} unit(s) closed by{" "}
          {po.closed_short_by_email ?? "Manager"} — “{po.closed_short_reason}”
        </div>
      ) : null}

      {po.cancelled_at ? (
        <div className="rounded-lg border border-red-200 bg-red-50/60 px-4 py-3 text-xs text-red-900">
          <strong>Cancelled:</strong> {po.cancellation_reason}
        </div>
      ) : null}

      {showCancelForm ? (
        <form
          onSubmit={handleCancelPo}
          className="flex flex-wrap items-end gap-3 rounded-xl border border-red-200 bg-red-50/40 p-4"
        >
          <div className="min-w-[260px] flex-1">
            <label htmlFor="po-cancel-reason" className="block text-xs font-medium text-stone-700">
              Cancellation Reason *
            </label>
            <input
              id="po-cancel-reason"
              required
              minLength={3}
              value={cancelReason}
              onChange={(event) => setCancelReason(event.target.value)}
              placeholder="e.g. Replaced by consolidated supplier order"
              className="mt-1 min-h-10 w-full rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm"
            />
          </div>
          <Button type="submit" variant="secondary" disabled={isBusy}>
            Confirm Cancel PO
          </Button>
        </form>
      ) : null}

      {showCloseShortForm ? (
        <form
          onSubmit={handleCloseShort}
          className="space-y-3 rounded-xl border border-amber-200 bg-amber-50/60 p-4"
        >
          <p className="text-xs text-amber-900">
            Closing short moves all remaining outstanding quantities ({po.total_outstanding_qty}) to
            Short Closed and marks this PO <strong>Received</strong> without adding inventory.
          </p>
          <div className="flex flex-wrap items-end gap-3">
            <div className="min-w-[260px] flex-1">
              <label
                htmlFor="close-short-reason"
                className="block text-xs font-medium text-stone-800"
              >
                Short-Closure Reason *
              </label>
              <input
                id="close-short-reason"
                required
                minLength={3}
                value={closeShortReason}
                onChange={(event) => setCloseShortReason(event.target.value)}
                placeholder="e.g. Supplier out of stock on remaining 30 units"
                className="mt-1 min-h-10 w-full rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm"
              />
            </div>
            <Button type="submit" disabled={isBusy}>
              Confirm Close Short
            </Button>
          </div>
        </form>
      ) : null}

      {showReceiveForm ? (
        <form
          onSubmit={handleRecordReceipt}
          className="space-y-4 rounded-xl border border-brand-200 bg-brand-50/40 p-4"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-sm font-semibold text-stone-900">Record Physical Delivery (GRN)</h3>
              <p className="text-xs text-stone-600">
                Only <strong>Accepted</strong> quantities increase inventory. Damaged and rejected
                counts are logged without increasing stock.
              </p>
            </div>
            <span className="font-mono text-[11px] text-stone-500">
              Key: {receiptIdempotencyKey}
            </span>
          </div>

          <div className="overflow-x-auto rounded-lg border border-stone-200 bg-white">
            <table className="w-full border-collapse text-left text-xs">
              <thead className="bg-stone-50 uppercase text-stone-600">
                <tr>
                  <th className="px-3 py-2">SKU / Item</th>
                  <th className="px-3 py-2 text-right">Outstanding</th>
                  <th className="px-3 py-2">Accepted</th>
                  <th className="px-3 py-2">Damaged</th>
                  <th className="px-3 py-2">Rejected</th>
                  <th className="px-3 py-2">Line Note</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-stone-200">
                {po.items
                  .filter((line) => Number(line.outstanding_qty) > 0)
                  .map((line) => {
                    const rowState = receiptRows[line.id] ?? {
                      accepted: line.outstanding_qty,
                      damaged: "0",
                      rejected: "0",
                      note: "",
                    };
                    const step = line.pricing_unit_snapshot === "KG" ? "0.001" : "1";
                    return (
                      <tr key={line.id}>
                        <td className="px-3 py-2">
                          <div className="font-semibold text-stone-900">
                            {line.product_name_snapshot}
                          </div>
                          <div className="font-mono text-stone-500">{line.sku_snapshot}</div>
                        </td>
                        <td className="px-3 py-2 text-right font-mono font-semibold text-stone-800">
                          {line.outstanding_qty}
                        </td>
                        <td className="px-3 py-2">
                          <input
                            aria-label={`Accepted qty for ${line.sku_snapshot}`}
                            type="number"
                            min="0"
                            step={step}
                            value={rowState.accepted}
                            onChange={(event) =>
                              setReceiptRows((prev) => ({
                                ...prev,
                                [line.id]: { ...rowState, accepted: event.target.value },
                              }))
                            }
                            className="min-h-9 w-24 rounded border border-stone-300 px-2 py-1 font-mono"
                          />
                        </td>
                        <td className="px-3 py-2">
                          <input
                            aria-label={`Damaged qty for ${line.sku_snapshot}`}
                            type="number"
                            min="0"
                            step={step}
                            value={rowState.damaged}
                            onChange={(event) =>
                              setReceiptRows((prev) => ({
                                ...prev,
                                [line.id]: { ...rowState, damaged: event.target.value },
                              }))
                            }
                            className="min-h-9 w-20 rounded border border-stone-300 px-2 py-1 font-mono"
                          />
                        </td>
                        <td className="px-3 py-2">
                          <input
                            aria-label={`Rejected qty for ${line.sku_snapshot}`}
                            type="number"
                            min="0"
                            step={step}
                            value={rowState.rejected}
                            onChange={(event) =>
                              setReceiptRows((prev) => ({
                                ...prev,
                                [line.id]: { ...rowState, rejected: event.target.value },
                              }))
                            }
                            className="min-h-9 w-20 rounded border border-stone-300 px-2 py-1 font-mono"
                          />
                        </td>
                        <td className="px-3 py-2">
                          <input
                            aria-label={`Receipt note for ${line.sku_snapshot}`}
                            value={rowState.note}
                            onChange={(event) =>
                              setReceiptRows((prev) => ({
                                ...prev,
                                [line.id]: { ...rowState, note: event.target.value },
                              }))
                            }
                            placeholder="Optional"
                            className="min-h-9 w-36 rounded border border-stone-300 px-2 py-1"
                          />
                        </td>
                      </tr>
                    );
                  })}
              </tbody>
            </table>
          </div>

          <div className="flex flex-wrap items-end gap-3">
            <div className="min-w-[240px] flex-1">
              <label htmlFor="grn-notes" className="block text-xs font-medium text-stone-700">
                Delivery Note / Carrier Ref
              </label>
              <input
                id="grn-notes"
                value={receiptNotes}
                onChange={(event) => setReceiptNotes(event.target.value)}
                placeholder="e.g. Pallet #2 short-shipped"
                className="mt-1 min-h-10 w-full rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm"
              />
            </div>
            <Button type="submit" disabled={isBusy}>
              {isBusy ? "Posting Receipt..." : "Post Goods Receipt"}
            </Button>
          </div>
        </form>
      ) : null}

      <form onSubmit={handleSaveDraft} className="space-y-3">
        <div className="overflow-x-auto rounded-xl border border-stone-200">
          <table className="w-full border-collapse text-left text-sm">
            <thead className="bg-stone-50 text-xs font-semibold uppercase tracking-wide text-stone-600">
              <tr>
                <th className="px-3.5 py-2.5">Product</th>
                <th className="px-3 py-2.5 text-right">Unit Cost</th>
                <th className="px-3 py-2.5 text-right">Ordered</th>
                <th className="px-3 py-2.5 text-right">Accepted</th>
                <th className="px-3 py-2.5 text-right">Damaged</th>
                <th className="px-3 py-2.5 text-right">Rejected</th>
                <th className="px-3 py-2.5 text-right">Short Closed</th>
                <th className="px-3 py-2.5 text-right">Outstanding</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-stone-200">
              {po.items.map((line) => (
                <tr key={line.id}>
                  <td className="px-3.5 py-2.5">
                    <div className="font-semibold text-stone-900">{line.product_name_snapshot}</div>
                    <div className="text-xs text-stone-500 font-mono">
                      {line.sku_snapshot} · {line.unit_display_label_snapshot}
                    </div>
                  </td>
                  <td className="px-3 py-2.5 text-right font-mono text-stone-700">
                    {formatEur(line.unit_cost_excl_vat_snapshot)}
                  </td>
                  <td className="px-3 py-2.5 text-right font-mono text-stone-900">
                    {po.status === "DRAFT" ? (
                      <input
                        aria-label={`Draft ordered qty for ${line.sku_snapshot}`}
                        type="number"
                        min={line.pricing_unit_snapshot === "KG" ? "0.001" : "1"}
                        step={line.pricing_unit_snapshot === "KG" ? "0.001" : "1"}
                        value={draftQtys[line.id] ?? line.ordered_qty}
                        onChange={(event) =>
                          setDraftQtys((prev) => ({
                            ...prev,
                            [line.id]: event.target.value,
                          }))
                        }
                        className="min-h-9 w-24 rounded border border-stone-300 px-2 py-1 text-right font-mono text-sm"
                      />
                    ) : (
                      line.ordered_qty
                    )}
                  </td>
                  <td className="px-3 py-2.5 text-right font-mono font-semibold text-brand-800">
                    {line.accepted_qty}
                  </td>
                  <td className="px-3 py-2.5 text-right font-mono text-amber-800">
                    {line.damaged_qty}
                  </td>
                  <td className="px-3 py-2.5 text-right font-mono text-red-700">
                    {line.rejected_qty}
                  </td>
                  <td className="px-3 py-2.5 text-right font-mono text-stone-600">
                    {line.short_closed_qty}
                  </td>
                  <td className="px-3 py-2.5 text-right font-mono font-semibold text-stone-900">
                    {line.outstanding_qty}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {po.status === "DRAFT" ? (
          <div className="flex flex-wrap items-end justify-between gap-3 pt-1">
            <div className="min-w-[240px] flex-1">
              <label htmlFor="po-draft-notes" className="block text-xs font-medium text-stone-700">
                Draft Notes
              </label>
              <input
                id="po-draft-notes"
                value={draftNotes}
                onChange={(event) => setDraftNotes(event.target.value)}
                className="mt-1 min-h-10 w-full rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm"
              />
            </div>
            <Button type="submit" variant="secondary" disabled={isBusy}>
              Save Draft Changes
            </Button>
          </div>
        ) : null}
      </form>

      <div className="space-y-2 border-t border-stone-200 pt-4">
        <h3 className="text-sm font-semibold text-stone-900">
          Goods Receipt History ({po.receipts.length})
        </h3>
        {po.receipts.length === 0 ? (
          <p className="text-xs text-stone-500">No deliveries recorded against this PO yet.</p>
        ) : (
          <div className="space-y-2">
            {po.receipts.map((receipt) => (
              <div
                key={receipt.id}
                className="rounded-lg border border-stone-200 bg-stone-50/70 p-3 text-xs"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-mono font-semibold text-stone-900">
                    {receipt.receipt_number}
                  </span>
                  <span className="text-stone-600">
                    By {receipt.received_by_email ?? receipt.received_by_user_id} ·{" "}
                    {new Date(receipt.received_at).toLocaleString()}
                  </span>
                </div>
                {receipt.notes ? (
                  <p className="mt-1 text-stone-700">Note: {receipt.notes}</p>
                ) : null}
                <ul className="mt-2 space-y-1 text-stone-700">
                  {receipt.items.map((item) => (
                    <li key={item.id} className="font-mono">
                      {item.sku_snapshot}: Accepted +{item.accepted_qty}
                      {Number(item.damaged_qty) > 0 ? ` · Damaged ${item.damaged_qty}` : ""}
                      {Number(item.rejected_qty) > 0 ? ` · Rejected ${item.rejected_qty}` : ""}
                      {item.note ? ` (${item.note})` : ""}
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        )}
      </div>
    </Card>
  );
}
