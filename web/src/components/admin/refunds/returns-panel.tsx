"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { formatDateTimeDublin } from "@/components/admin/ops/ops-helpers";
import {
  formatReturnMethodLabel,
  formatReturnStatusLabel,
  parseRefundsBffError,
  returnStatusTone,
} from "@/components/admin/refunds/refunds-helpers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import type {
  ReturnListResponse,
  ReturnResponse,
  ReturnStatus,
} from "@/lib/returns-refunds/types";

export interface ReturnsPanelProps {
  onSessionExpired: () => void;
  onDataChanged: () => void;
}

const RETURN_STATUS_OPTIONS: Array<{ value: "" | ReturnStatus; label: string }> = [
  { value: "", label: "All statuses" },
  { value: "REQUESTED", label: "Requested" },
  { value: "AUTHORIZED", label: "Authorized" },
  { value: "RECEIVED", label: "Received" },
  { value: "INSPECTED", label: "Inspected" },
  { value: "REJECTED", label: "Rejected" },
  { value: "CANCELLED", label: "Cancelled" },
];

export function ReturnsPanel({ onSessionExpired, onDataChanged }: ReturnsPanelProps) {
  const [returnsList, setReturnsList] = useState<ReturnResponse[]>([]);
  const [total, setTotal] = useState(0);
  const [statusFilter, setStatusFilter] = useState<"" | ReturnStatus>("");
  const [searchQuery, setSearchQuery] = useState("");
  const [appliedQuery, setAppliedQuery] = useState("");
  const [isLoading, setIsLoading] = useState(true);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [selected, setSelected] = useState<ReturnResponse | null>(null);

  const [receiveQtys, setReceiveQtys] = useState<Record<string, string>>({});
  const [inspectBreakdown, setInspectBreakdown] = useState<
    Record<string, { restockable: string; damaged: string; disposed: string; note: string }>
  >({});
  const [decisionNote, setDecisionNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  function hydrateEditors(ret: ReturnResponse | null) {
    if (!ret) {
      setReceiveQtys({});
      setInspectBreakdown({});
      return;
    }
    const nextRec: Record<string, string> = {};
    const nextInsp: Record<
      string,
      { restockable: string; damaged: string; disposed: string; note: string }
    > = {};
    for (const item of ret.items) {
      nextRec[item.id] = item.requested_qty;
      const baseRecv = Number(item.received_qty) > 0 ? item.received_qty : item.requested_qty;
      nextInsp[item.id] = {
        restockable: ret.status === "INSPECTED" ? item.restockable_qty : baseRecv,
        damaged: item.damaged_qty,
        disposed: item.disposed_qty,
        note: item.inspection_note ?? "",
      };
    }
    setReceiveQtys(nextRec);
    setInspectBreakdown(nextInsp);
  }

  const loadReturns = useCallback(async () => {
    setIsLoading(true);
    setErrorMessage(null);
    try {
      const qs = new URLSearchParams({ limit: "50", offset: "0" });
      if (statusFilter) {
        qs.set("status", statusFilter);
      }
      if (appliedQuery) {
        qs.set("q", appliedQuery);
      }
      const resp = await fetch(`/api/admin/returns?${qs.toString()}`, {
        method: "GET",
        credentials: "same-origin",
      });
      if (resp.status === 401) {
        onSessionExpired();
        return;
      }
      if (!resp.ok) {
        setErrorMessage(await parseRefundsBffError(resp, "Unable to load physical returns."));
        return;
      }
      const data = (await resp.json()) as ReturnListResponse;
      setReturnsList(data.items);
      setTotal(data.total);
      setSelected((prev) => {
        const nextMatch =
          (prev && data.items.find((item) => item.id === prev.id)) ?? data.items[0] ?? null;
        setSelectedId(nextMatch?.id ?? null);
        hydrateEditors(nextMatch);
        return nextMatch;
      });
    } catch {
      setErrorMessage("Network error while loading physical returns.");
    } finally {
      setIsLoading(false);
    }
  }, [appliedQuery, onSessionExpired, statusFilter]);

  useEffect(() => {
    void loadReturns();
  }, [loadReturns]);

  function selectReturn(ret: ReturnResponse) {
    setSelectedId(ret.id);
    setSelected(ret);
    hydrateEditors(ret);
    setDecisionNote("");
    setStatusMessage(null);
    setErrorMessage(null);
  }

  function handleSearch(e: FormEvent) {
    e.preventDefault();
    setAppliedQuery(searchQuery.trim());
  }

  async function runReturnMutation(
    url: string,
    body: unknown,
    successText: string,
    idempotencyKey?: string,
  ) {
    setBusy(true);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const resp = await fetch(url, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          ...(idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {}),
        },
        body: JSON.stringify(body),
      });
      if (resp.status === 401) {
        onSessionExpired();
        return;
      }
      if (!resp.ok) {
        setErrorMessage(await parseRefundsBffError(resp, "Return update failed."));
        return;
      }
      const updated = (await resp.json()) as ReturnResponse;
      setSelected(updated);
      setSelectedId(updated.id);
      hydrateEditors(updated);
      setStatusMessage(successText);
      await loadReturns();
      onDataChanged();
    } catch {
      setErrorMessage("Network error while updating physical return.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-4">
      <Card className="p-4 sm:p-5">
        <form onSubmit={handleSearch} className="flex flex-wrap items-end gap-3">
          <div className="min-w-[200px] flex-1">
            <Input
              id="returns-search"
              label="Search physical returns"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Return #, order #, or reason"
            />
          </div>
          <div>
            <label
              htmlFor="returns-status-filter"
              className="mb-1.5 block text-xs font-semibold uppercase tracking-wide text-stone-600"
            >
              Status
            </label>
            <select
              id="returns-status-filter"
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value as "" | ReturnStatus)}
              className="h-10 rounded-xl border border-stone-300 bg-white px-3 text-sm text-stone-900"
            >
              {RETURN_STATUS_OPTIONS.map((opt) => (
                <option key={opt.label} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>
          <Button type="submit" variant="secondary">
            Filter
          </Button>
        </form>
      </Card>

      {errorMessage ? (
        <p
          role="alert"
          className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm font-medium text-red-900"
        >
          {errorMessage}
        </p>
      ) : null}

      {statusMessage ? (
        <p
          role="status"
          className="rounded-xl border border-brand-600/25 bg-brand-100 px-4 py-3 text-sm font-medium text-brand-900"
        >
          {statusMessage}
        </p>
      ) : null}

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.25fr)]">
        <Card className="p-4 sm:p-5">
          <h2 className="mb-3 text-base font-bold text-stone-900">Physical Returns ({total})</h2>
          {isLoading ? (
            <p className="py-8 text-sm text-stone-500">Loading physical returns...</p>
          ) : returnsList.length === 0 ? (
            <p className="py-8 text-sm text-stone-500">No physical returns match this filter.</p>
          ) : (
            <ul className="space-y-2.5">
              {returnsList.map((ret) => {
                const active = ret.id === selectedId;
                return (
                  <li key={ret.id}>
                    <button
                      type="button"
                      onClick={() => selectReturn(ret)}
                      className={`w-full rounded-xl border p-3.5 text-left transition-colors ${
                        active
                          ? "border-brand-600 bg-brand-50/60"
                          : "border-stone-200 bg-white hover:border-stone-300"
                      }`}
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-mono text-xs font-bold text-stone-900">
                          {ret.return_number}
                        </span>
                        <Badge tone={returnStatusTone(ret.status)}>
                          {formatReturnStatusLabel(ret.status)}
                        </Badge>
                      </div>
                      <div className="mt-1.5 flex items-center justify-between text-xs text-stone-600">
                        <span>{ret.order_number ?? ret.order_id}</span>
                        <span>{formatReturnMethodLabel(ret.return_method)}</span>
                      </div>
                      <p className="mt-1 truncate text-xs text-stone-500">{ret.reason}</p>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </Card>

        <Card className="space-y-4 p-5 sm:p-6">
          {selected ? (
            <>
              <div className="flex flex-wrap items-start justify-between gap-3 border-b border-stone-200 pb-4">
                <div>
                  <p className="font-mono text-xs font-semibold text-stone-500">
                    {selected.return_number}
                  </p>
                  <h3 className="mt-0.5 text-lg font-bold text-stone-900">
                    Order{" "}
                    <Link
                      href={`/admin/orders?order=${selected.order_id}`}
                      className="text-brand-700 underline underline-offset-2"
                    >
                      {selected.order_number ?? selected.order_id}
                    </Link>
                  </h3>
                  <p className="mt-1 text-xs text-stone-500">
                    {formatReturnMethodLabel(selected.return_method)} · Created{" "}
                    {formatDateTimeDublin(selected.created_at)}
                  </p>
                </div>
                <Badge tone={returnStatusTone(selected.status)}>
                  {formatReturnStatusLabel(selected.status)}
                </Badge>
              </div>

              <p className="rounded-xl bg-stone-50 px-3.5 py-2.5 text-xs text-stone-700">
                {selected.reason}
              </p>

              <div className="space-y-2.5">
                <h4 className="text-xs font-semibold uppercase tracking-wide text-stone-600">
                  Returned Items ({selected.items.length})
                </h4>
                {selected.items.map((item) => (
                  <div
                    key={item.id}
                    className="space-y-2 rounded-xl border border-stone-200 p-3.5 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <p className="font-semibold text-stone-900">{item.product_name_snapshot}</p>
                        <p className="font-mono text-[11px] text-stone-500">
                          {item.sku_snapshot} · Requested: {item.requested_qty} · Received:{" "}
                          {item.received_qty}
                        </p>
                      </div>
                      {selected.status === "INSPECTED" ? (
                        <span className="font-medium text-brand-900">
                          Restocked {item.restockable_qty} · Damaged {item.damaged_qty} · Disposed{" "}
                          {item.disposed_qty}
                        </span>
                      ) : null}
                    </div>

                    {selected.status === "REQUESTED" || selected.status === "AUTHORIZED" ? (
                      <Input
                        id={`recv-${item.id}`}
                        label={`Received qty (max ${item.requested_qty})`}
                        value={receiveQtys[item.id] ?? item.requested_qty}
                        onChange={(e) =>
                          setReceiveQtys((prev) => ({ ...prev, [item.id]: e.target.value }))
                        }
                        disabled={busy}
                      />
                    ) : null}

                    {selected.status === "RECEIVED" && Number(item.received_qty) > 0 ? (
                      <div className="grid gap-2 sm:grid-cols-4">
                        <Input
                          id={`insp-restock-${item.id}`}
                          label="Restockable"
                          value={inspectBreakdown[item.id]?.restockable ?? item.received_qty}
                          onChange={(e) =>
                            setInspectBreakdown((prev) => ({
                              ...prev,
                              [item.id]: {
                                ...(prev[item.id] ?? {
                                  restockable: item.received_qty,
                                  damaged: "0",
                                  disposed: "0",
                                  note: "",
                                }),
                                restockable: e.target.value,
                              },
                            }))
                          }
                          disabled={busy}
                        />
                        <Input
                          id={`insp-damaged-${item.id}`}
                          label="Damaged"
                          value={inspectBreakdown[item.id]?.damaged ?? "0"}
                          onChange={(e) =>
                            setInspectBreakdown((prev) => ({
                              ...prev,
                              [item.id]: {
                                ...(prev[item.id] ?? {
                                  restockable: item.received_qty,
                                  damaged: "0",
                                  disposed: "0",
                                  note: "",
                                }),
                                damaged: e.target.value,
                              },
                            }))
                          }
                          disabled={busy}
                        />
                        <Input
                          id={`insp-disposed-${item.id}`}
                          label="Disposed"
                          value={inspectBreakdown[item.id]?.disposed ?? "0"}
                          onChange={(e) =>
                            setInspectBreakdown((prev) => ({
                              ...prev,
                              [item.id]: {
                                ...(prev[item.id] ?? {
                                  restockable: item.received_qty,
                                  damaged: "0",
                                  disposed: "0",
                                  note: "",
                                }),
                                disposed: e.target.value,
                              },
                            }))
                          }
                          disabled={busy}
                        />
                        <Input
                          id={`insp-note-${item.id}`}
                          label="Inspection note"
                          value={inspectBreakdown[item.id]?.note ?? ""}
                          onChange={(e) =>
                            setInspectBreakdown((prev) => ({
                              ...prev,
                              [item.id]: {
                                ...(prev[item.id] ?? {
                                  restockable: item.received_qty,
                                  damaged: "0",
                                  disposed: "0",
                                  note: "",
                                }),
                                note: e.target.value,
                              },
                            }))
                          }
                          disabled={busy}
                        />
                      </div>
                    ) : null}
                  </div>
                ))}
              </div>

              {selected.status === "REQUESTED" ||
              selected.status === "AUTHORIZED" ||
              selected.status === "RECEIVED" ? (
                <div className="space-y-3 border-t border-stone-200 pt-4">
                  <Input
                    id="return-decision-note"
                    label="Notes"
                    value={decisionNote}
                    onChange={(e) => setDecisionNote(e.target.value)}
                    placeholder="Optional receipt, authorization, or inspection notes"
                    disabled={busy}
                  />
                  <div className="flex flex-wrap gap-2">
                    {selected.status === "REQUESTED" ? (
                      <>
                        <Button
                          type="button"
                          variant="secondary"
                          disabled={busy}
                          onClick={() =>
                            void runReturnMutation(
                              `/api/admin/returns/${selected.id}/authorize`,
                              { ...(decisionNote.trim() ? { note: decisionNote.trim() } : {}) },
                              `Authorized ${selected.return_number}.`,
                            )
                          }
                        >
                          Authorize Return
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          disabled={busy}
                          onClick={() =>
                            void runReturnMutation(
                              `/api/admin/returns/${selected.id}/reject`,
                              { ...(decisionNote.trim() ? { note: decisionNote.trim() } : {}) },
                              `Rejected ${selected.return_number}.`,
                            )
                          }
                        >
                          Reject Return
                        </Button>
                      </>
                    ) : null}

                    {selected.status === "REQUESTED" || selected.status === "AUTHORIZED" ? (
                      <Button
                        type="button"
                        variant="primary"
                        disabled={busy}
                        onClick={() =>
                          void runReturnMutation(
                            `/api/admin/returns/${selected.id}/receive`,
                            {
                              items: selected.items.map((item) => ({
                                return_item_id: item.id,
                                received_qty: (receiveQtys[item.id] ?? item.requested_qty).trim(),
                              })),
                              ...(decisionNote.trim() ? { notes: decisionNote.trim() } : {}),
                            },
                            `Recorded physical receipt for ${selected.return_number}.`,
                            `ret-receive-${selected.id}-${Date.now()}`,
                          )
                        }
                      >
                        Record Physical Receipt
                      </Button>
                    ) : null}

                    {selected.status === "RECEIVED" ? (
                      <Button
                        type="button"
                        variant="primary"
                        disabled={busy}
                        onClick={() =>
                          void runReturnMutation(
                            `/api/admin/returns/${selected.id}/inspect`,
                            {
                              items: selected.items
                                .filter((item) => Number(item.received_qty) > 0)
                                .map((item) => {
                                  const state = inspectBreakdown[item.id] ?? {
                                    restockable: item.received_qty,
                                    damaged: "0",
                                    disposed: "0",
                                    note: "",
                                  };
                                  return {
                                    return_item_id: item.id,
                                    restockable_qty: state.restockable.trim() || "0",
                                    damaged_qty: state.damaged.trim() || "0",
                                    disposed_qty: state.disposed.trim() || "0",
                                    ...(state.note.trim()
                                      ? { inspection_note: state.note.trim() }
                                      : {}),
                                  };
                                }),
                              ...(decisionNote.trim()
                                ? { inspection_notes: decisionNote.trim() }
                                : {}),
                            },
                            `Inspected ${selected.return_number} and restocked approved items.`,
                            `ret-inspect-${selected.id}-${Date.now()}`,
                          )
                        }
                      >
                        Inspect &amp; Restock
                      </Button>
                    ) : null}
                  </div>
                </div>
              ) : null}
            </>
          ) : (
            <p className="py-8 text-sm text-stone-500">
              Select a physical return to authorize, record receipt, or inspect returned stock.
            </p>
          )}
        </Card>
      </div>
    </div>
  );
}
