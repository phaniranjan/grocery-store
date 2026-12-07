"use client";

import { useState, type FormEvent } from "react";
import {
  formatDateTimeDublin,
  formatFulfilmentTypeLabel,
  formatSlotWindow,
  parseOpsBffError,
} from "@/components/admin/ops/ops-helpers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { isManagerRole, type UserRole } from "@/lib/auth/roles";
import type { FulfilmentType, SlotGenerateResponse, SlotResponse } from "@/lib/ops/types";

export interface SlotsPanelProps {
  slots: SlotResponse[];
  isLoading: boolean;
  userRole: UserRole;
  typeFilter: "" | FulfilmentType;
  onTypeFilterChange: (nextType: "" | FulfilmentType) => void;
  onRefresh: () => void;
  onStatusMessage: (message: string | null) => void;
  onErrorMessage: (message: string | null) => void;
  onSessionExpired: () => void;
}

function getDefaultTodayDate(): string {
  return new Date().toISOString().slice(0, 10);
}

export function SlotsPanel({
  slots,
  isLoading,
  userRole,
  typeFilter,
  onTypeFilterChange,
  onRefresh,
  onStatusMessage,
  onErrorMessage,
  onSessionExpired,
}: SlotsPanelProps) {
  const canManageSlots = isManagerRole(userRole);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [showGenerate, setShowGenerate] = useState(false);
  const [showCreate, setShowCreate] = useState(false);

  // Generate form state
  const [genStartDate, setGenStartDate] = useState(getDefaultTodayDate);
  const [genDays, setGenDays] = useState("7");
  const [genType, setGenType] = useState<FulfilmentType>("DELIVERY");
  const [genStartTime, setGenStartTime] = useState("09:00");
  const [genEndTime, setGenEndTime] = useState("11:00");
  const [genCutoffMinutes, setGenCutoffMinutes] = useState("120");
  const [genMaxOrders, setGenMaxOrders] = useState("10");

  // Ad-hoc create form state
  const [createType, setCreateType] = useState<FulfilmentType>("COLLECTION");
  const [createDate, setCreateDate] = useState(getDefaultTodayDate);
  const [createStartTime, setCreateStartTime] = useState("16:00");
  const [createEndTime, setCreateEndTime] = useState("18:00");
  const [createCutoffMinutes, setCreateCutoffMinutes] = useState("60");
  const [createMaxOrders, setCreateMaxOrders] = useState("8");

  // Inline capacity editor
  const [editCapacitySlotId, setEditCapacitySlotId] = useState<string | null>(null);
  const [capacityInput, setCapacityInput] = useState("");

  async function handleGenerateSubmit(e: FormEvent) {
    e.preventDefault();
    setBusyKey("generate");
    onErrorMessage(null);
    onStatusMessage(null);
    try {
      const response = await fetch("/api/admin/fulfilment/slots/generate", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          start_date: genStartDate,
          days: Number.parseInt(genDays, 10) || 7,
          skip_existing: true,
          templates: [
            {
              slot_type: genType,
              start_time: `${genStartTime}:00`,
              end_time: `${genEndTime}:00`,
              cutoff_minutes_before: Number.parseInt(genCutoffMinutes, 10) || 120,
              max_orders: Number.parseInt(genMaxOrders, 10) || 10,
              is_blocked: false,
            },
          ],
        }),
      });
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        onErrorMessage(await parseOpsBffError(response, "Unable to generate slots."));
        return;
      }
      const result = (await response.json()) as SlotGenerateResponse;
      setShowGenerate(false);
      onStatusMessage(
        `Generated ${result.created_count} new slot${result.created_count === 1 ? "" : "s"} (${result.skipped_count} existing skipped).`,
      );
      onRefresh();
    } catch {
      onErrorMessage("Network error while generating slots.");
    } finally {
      setBusyKey(null);
    }
  }

  async function handleCreateSubmit(e: FormEvent) {
    e.preventDefault();
    setBusyKey("create");
    onErrorMessage(null);
    onStatusMessage(null);
    try {
      const startIso = new Date(`${createDate}T${createStartTime}:00Z`);
      const endIso = new Date(`${createDate}T${createEndTime}:00Z`);
      const cutoffMins = Number.parseInt(createCutoffMinutes, 10) || 60;
      const cutoffIso = new Date(startIso.getTime() - cutoffMins * 60 * 1000);

      const response = await fetch("/api/admin/fulfilment/slots", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          slot_type: createType,
          slot_date: createDate,
          starts_at: startIso.toISOString(),
          ends_at: endIso.toISOString(),
          cutoff_at: cutoffIso.toISOString(),
          max_orders: Number.parseInt(createMaxOrders, 10) || 8,
          is_blocked: false,
        }),
      });
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        onErrorMessage(await parseOpsBffError(response, "Unable to create slot."));
        return;
      }
      const created = (await response.json()) as SlotResponse;
      setShowCreate(false);
      onStatusMessage(`Created ${formatFulfilmentTypeLabel(created.slot_type)} slot ${formatSlotWindow(created)}.`);
      onRefresh();
    } catch {
      onErrorMessage("Network error while creating slot.");
    } finally {
      setBusyKey(null);
    }
  }

  async function handleSlotPatch(
    slot: SlotResponse,
    payload: { is_blocked?: boolean; max_orders?: number },
    successText: string,
  ) {
    setBusyKey(`slot-${slot.id}`);
    onErrorMessage(null);
    onStatusMessage(null);
    try {
      const response = await fetch(`/api/admin/fulfilment/slots/${slot.id}`, {
        method: "PATCH",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (response.status === 401) {
        onSessionExpired();
        return;
      }
      if (!response.ok) {
        onErrorMessage(await parseOpsBffError(response, "Unable to update slot."));
        return;
      }
      setEditCapacitySlotId(null);
      onStatusMessage(successText);
      onRefresh();
    } catch {
      onErrorMessage("Network error while updating slot.");
    } finally {
      setBusyKey(null);
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-stone-200 bg-stone-50 p-4">
        <div className="flex flex-wrap items-center gap-3">
          <div>
            <label htmlFor="slots-type-filter" className="block text-xs font-medium text-stone-700">
              Slot Type
            </label>
            <select
              id="slots-type-filter"
              value={typeFilter}
              onChange={(e) => onTypeFilterChange(e.target.value as "" | FulfilmentType)}
              className="mt-1 rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-sm text-stone-900"
            >
              <option value="">All slot types</option>
              <option value="DELIVERY">Home Delivery</option>
              <option value="COLLECTION">Click &amp; Collect</option>
            </select>
          </div>
          <Button
            type="button"
            variant="secondary"
            disabled={isLoading}
            onClick={onRefresh}
            className="mt-5 min-h-9 px-3 py-1.5 text-xs"
          >
            Refresh
          </Button>
        </div>

        {canManageSlots ? (
          <div className="flex flex-wrap gap-2">
            <Button
              type="button"
              className="min-h-9 px-3 py-1.5 text-xs"
              onClick={() => {
                setShowCreate(false);
                setShowGenerate((prev) => !prev);
              }}
            >
              Generate Slots
            </Button>
            <Button
              type="button"
              variant="secondary"
              className="min-h-9 px-3 py-1.5 text-xs"
              onClick={() => {
                setShowGenerate(false);
                setShowCreate((prev) => !prev);
              }}
            >
              Create Slot
            </Button>
          </div>
        ) : (
          <p className="text-xs text-stone-600">
            Read-only schedule: slot generation and capacity controls require Store Manager or System Admin.
          </p>
        )}
      </div>

      {canManageSlots && showGenerate ? (
        <Card className="p-4">
          <h3 className="text-sm font-semibold text-stone-900">Generate Recurring Slots</h3>
          <form onSubmit={handleGenerateSubmit} className="mt-3 grid gap-3 sm:grid-cols-4">
            <div>
              <label htmlFor="gen-type" className="block text-xs font-medium text-stone-700">
                Type
              </label>
              <select
                id="gen-type"
                value={genType}
                onChange={(e) => setGenType(e.target.value as FulfilmentType)}
                className="mt-1 w-full rounded border border-stone-300 bg-white px-2.5 py-1.5 text-sm"
              >
                <option value="DELIVERY">Home Delivery</option>
                <option value="COLLECTION">Click &amp; Collect</option>
              </select>
            </div>
            <div>
              <label htmlFor="gen-start-date" className="block text-xs font-medium text-stone-700">
                Start Date
              </label>
              <input
                id="gen-start-date"
                type="date"
                value={genStartDate}
                onChange={(e) => setGenStartDate(e.target.value)}
                className="mt-1 w-full rounded border border-stone-300 bg-white px-2.5 py-1.5 text-sm"
              />
            </div>
            <div>
              <label htmlFor="gen-days" className="block text-xs font-medium text-stone-700">
                Days
              </label>
              <input
                id="gen-days"
                type="number"
                min={1}
                max={60}
                value={genDays}
                onChange={(e) => setGenDays(e.target.value)}
                className="mt-1 w-full rounded border border-stone-300 bg-white px-2.5 py-1.5 text-sm"
              />
            </div>
            <div>
              <label htmlFor="gen-max-orders" className="block text-xs font-medium text-stone-700">
                Max Orders
              </label>
              <input
                id="gen-max-orders"
                type="number"
                min={1}
                value={genMaxOrders}
                onChange={(e) => setGenMaxOrders(e.target.value)}
                className="mt-1 w-full rounded border border-stone-300 bg-white px-2.5 py-1.5 text-sm"
              />
            </div>
            <div>
              <label htmlFor="gen-start-time" className="block text-xs font-medium text-stone-700">
                Start Time
              </label>
              <input
                id="gen-start-time"
                type="time"
                value={genStartTime}
                onChange={(e) => setGenStartTime(e.target.value)}
                className="mt-1 w-full rounded border border-stone-300 bg-white px-2.5 py-1.5 text-sm"
              />
            </div>
            <div>
              <label htmlFor="gen-end-time" className="block text-xs font-medium text-stone-700">
                End Time
              </label>
              <input
                id="gen-end-time"
                type="time"
                value={genEndTime}
                onChange={(e) => setGenEndTime(e.target.value)}
                className="mt-1 w-full rounded border border-stone-300 bg-white px-2.5 py-1.5 text-sm"
              />
            </div>
            <div>
              <label htmlFor="gen-cutoff" className="block text-xs font-medium text-stone-700">
                Cutoff (mins before)
              </label>
              <input
                id="gen-cutoff"
                type="number"
                min={0}
                value={genCutoffMinutes}
                onChange={(e) => setGenCutoffMinutes(e.target.value)}
                className="mt-1 w-full rounded border border-stone-300 bg-white px-2.5 py-1.5 text-sm"
              />
            </div>
            <div className="flex items-end gap-2">
              <Button
                type="submit"
                className="min-h-9 px-3 py-1.5 text-xs"
                disabled={busyKey !== null}
              >
                {busyKey === "generate" ? "Generating..." : "Run Generator"}
              </Button>
              <Button
                type="button"
                variant="ghost"
                className="min-h-9 px-3 py-1.5 text-xs"
                onClick={() => setShowGenerate(false)}
              >
                Cancel
              </Button>
            </div>
          </form>
        </Card>
      ) : null}

      {canManageSlots && showCreate ? (
        <Card className="p-4">
          <h3 className="text-sm font-semibold text-stone-900">Create Ad-Hoc Slot</h3>
          <form onSubmit={handleCreateSubmit} className="mt-3 grid gap-3 sm:grid-cols-3">
            <div>
              <label htmlFor="create-slot-type" className="block text-xs font-medium text-stone-700">
                Type
              </label>
              <select
                id="create-slot-type"
                value={createType}
                onChange={(e) => setCreateType(e.target.value as FulfilmentType)}
                className="mt-1 w-full rounded border border-stone-300 bg-white px-2.5 py-1.5 text-sm"
              >
                <option value="DELIVERY">Home Delivery</option>
                <option value="COLLECTION">Click &amp; Collect</option>
              </select>
            </div>
            <div>
              <label htmlFor="create-slot-date" className="block text-xs font-medium text-stone-700">
                Date (UTC)
              </label>
              <input
                id="create-slot-date"
                type="date"
                value={createDate}
                onChange={(e) => setCreateDate(e.target.value)}
                className="mt-1 w-full rounded border border-stone-300 bg-white px-2.5 py-1.5 text-sm"
              />
            </div>
            <div>
              <label htmlFor="create-max-orders" className="block text-xs font-medium text-stone-700">
                Max Orders
              </label>
              <input
                id="create-max-orders"
                type="number"
                min={1}
                value={createMaxOrders}
                onChange={(e) => setCreateMaxOrders(e.target.value)}
                className="mt-1 w-full rounded border border-stone-300 bg-white px-2.5 py-1.5 text-sm"
              />
            </div>
            <div>
              <label htmlFor="create-start-time" className="block text-xs font-medium text-stone-700">
                Start Time (UTC)
              </label>
              <input
                id="create-start-time"
                type="time"
                value={createStartTime}
                onChange={(e) => setCreateStartTime(e.target.value)}
                className="mt-1 w-full rounded border border-stone-300 bg-white px-2.5 py-1.5 text-sm"
              />
            </div>
            <div>
              <label htmlFor="create-end-time" className="block text-xs font-medium text-stone-700">
                End Time (UTC)
              </label>
              <input
                id="create-end-time"
                type="time"
                value={createEndTime}
                onChange={(e) => setCreateEndTime(e.target.value)}
                className="mt-1 w-full rounded border border-stone-300 bg-white px-2.5 py-1.5 text-sm"
              />
            </div>
            <div>
              <label htmlFor="create-cutoff" className="block text-xs font-medium text-stone-700">
                Cutoff (mins before)
              </label>
              <input
                id="create-cutoff"
                type="number"
                min={0}
                value={createCutoffMinutes}
                onChange={(e) => setCreateCutoffMinutes(e.target.value)}
                className="mt-1 w-full rounded border border-stone-300 bg-white px-2.5 py-1.5 text-sm"
              />
            </div>
            <div className="sm:col-span-3 flex gap-2">
              <Button
                type="submit"
                className="min-h-9 px-3 py-1.5 text-xs"
                disabled={busyKey !== null}
              >
                {busyKey === "create" ? "Creating..." : "Save Slot"}
              </Button>
              <Button
                type="button"
                variant="ghost"
                className="min-h-9 px-3 py-1.5 text-xs"
                onClick={() => setShowCreate(false)}
              >
                Cancel
              </Button>
            </div>
          </form>
        </Card>
      ) : null}

      <Card className="p-4">
        <h2 className="text-base font-semibold text-stone-900">
          Scheduled Slots ({slots.length})
        </h2>

        {isLoading ? (
          <p className="mt-4 text-sm text-stone-500">Loading scheduled slots...</p>
        ) : slots.length === 0 ? (
          <p className="mt-4 text-sm text-stone-500">No slots scheduled for the selected filter.</p>
        ) : (
          <div className="mt-3 overflow-x-auto">
            <table className="min-w-full divide-y divide-stone-200 text-left text-xs">
              <thead>
                <tr className="text-stone-500">
                  <th className="py-2 pr-3 font-semibold">Window</th>
                  <th className="py-2 px-3 font-semibold">Type</th>
                  <th className="py-2 px-3 font-semibold">Cutoff</th>
                  <th className="py-2 px-3 font-semibold">Capacity</th>
                  <th className="py-2 px-3 font-semibold">Status</th>
                  {canManageSlots ? <th className="py-2 pl-3 font-semibold">Actions</th> : null}
                </tr>
              </thead>
              <tbody className="divide-y divide-stone-100">
                {slots.map((slot) => (
                  <tr key={slot.id} className="align-top">
                    <td className="py-2.5 pr-3 font-medium text-stone-900">
                      {formatSlotWindow(slot)}
                    </td>
                    <td className="py-2.5 px-3 text-stone-700">
                      {formatFulfilmentTypeLabel(slot.slot_type)}
                    </td>
                    <td className="py-2.5 px-3 text-stone-600">
                      {formatDateTimeDublin(slot.cutoff_at)}
                    </td>
                    <td className="py-2.5 px-3 text-stone-800">
                      {slot.reserved_count} / {slot.max_orders} ({slot.remaining_capacity} left)
                    </td>
                    <td className="py-2.5 px-3">
                      <Badge
                        tone={slot.is_blocked ? "red" : slot.is_open ? "brand" : "neutral"}
                      >
                        {slot.is_blocked ? "Blocked" : slot.is_open ? "Open" : "Closed"}
                      </Badge>
                    </td>
                    {canManageSlots ? (
                      <td className="py-2.5 pl-3">
                        <div className="flex flex-wrap gap-1.5">
                          <Button
                            type="button"
                            variant="secondary"
                            className="min-h-8 px-2.5 py-1 text-xs"
                            disabled={busyKey !== null}
                            onClick={() =>
                              void handleSlotPatch(
                                slot,
                                { is_blocked: !slot.is_blocked },
                                slot.is_blocked
                                  ? `Unblocked slot ${formatSlotWindow(slot)}.`
                                  : `Blocked slot ${formatSlotWindow(slot)}.`,
                              )
                            }
                          >
                            {slot.is_blocked ? "Unblock" : "Block"}
                          </Button>
                          <Button
                            type="button"
                            variant="ghost"
                            className="min-h-8 px-2.5 py-1 text-xs"
                            disabled={busyKey !== null}
                            onClick={() => {
                              setEditCapacitySlotId(slot.id);
                              setCapacityInput(String(slot.max_orders));
                            }}
                          >
                            Edit Capacity
                          </Button>
                        </div>
                        {editCapacitySlotId === slot.id ? (
                          <div className="mt-2 flex items-center gap-2">
                            <input
                              aria-label={`Max orders for ${formatSlotWindow(slot)}`}
                              type="number"
                              min={Math.max(1, slot.reserved_count)}
                              value={capacityInput}
                              onChange={(e) => setCapacityInput(e.target.value)}
                              className="w-20 rounded border border-stone-300 bg-white px-2 py-1 text-xs"
                            />
                            <Button
                              type="button"
                              className="min-h-8 px-2.5 py-1 text-xs"
                              disabled={busyKey !== null}
                              onClick={() => {
                                const parsed = Number.parseInt(capacityInput, 10);
                                if (!Number.isFinite(parsed) || parsed <= 0) {
                                  onErrorMessage("Max orders must be greater than zero.");
                                  return;
                                }
                                void handleSlotPatch(
                                  slot,
                                  { max_orders: parsed },
                                  `Updated capacity for ${formatSlotWindow(slot)} to ${parsed}.`,
                                );
                              }}
                            >
                              Save
                            </Button>
                            <Button
                              type="button"
                              variant="ghost"
                              className="min-h-8 px-2.5 py-1 text-xs"
                              onClick={() => setEditCapacitySlotId(null)}
                            >
                              Cancel
                            </Button>
                          </div>
                        ) : null}
                      </td>
                    ) : null}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}
