"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { AdminPortalHeader } from "@/components/admin/admin-session-gate";
import { CollectionsDeskPanel } from "@/components/admin/fulfilment/collections-desk-panel";
import { DeliveryManifestPanel } from "@/components/admin/fulfilment/delivery-manifest-panel";
import { SlotsPanel } from "@/components/admin/fulfilment/slots-panel";
import { parseOpsBffError } from "@/components/admin/ops/ops-helpers";
import { Card } from "@/components/ui/card";
import type { AuthenticatedUser } from "@/lib/auth/roles";
import type { AdminSlotListResponse, FulfilmentType, SlotResponse } from "@/lib/ops/types";

export type FulfilmentTab = "deliveries" | "collections" | "slots";

export interface AdminFulfilmentWorkspaceProps {
  user: AuthenticatedUser;
  initialTab?: FulfilmentTab;
}

export function AdminFulfilmentWorkspace({
  user,
  initialTab = "deliveries",
}: AdminFulfilmentWorkspaceProps) {
  const router = useRouter();
  const routerRef = useRef(router);
  routerRef.current = router;

  const [activeTab, setActiveTab] = useState<FulfilmentTab>(initialTab);
  const [slots, setSlots] = useState<SlotResponse[]>([]);
  const [slotTypeFilter, setSlotTypeFilter] = useState<"" | FulfilmentType>("");
  const [isLoadingSlots, setIsLoadingSlots] = useState(true);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);

  const handleSessionExpired = useCallback(() => {
    routerRef.current.replace("/admin/login?reason=session_expired");
  }, []);

  const loadSlots = useCallback(
    async (nextType: "" | FulfilmentType = slotTypeFilter) => {
      setIsLoadingSlots(true);
      try {
        const params = new URLSearchParams();
        if (nextType) {
          params.set("type", nextType);
        }
        const suffix = params.toString() ? `?${params.toString()}` : "";
        const response = await fetch(`/api/admin/fulfilment/slots${suffix}`, {
          method: "GET",
          credentials: "same-origin",
        });
        if (response.status === 401) {
          handleSessionExpired();
          return;
        }
        if (!response.ok) {
          setErrorMessage(await parseOpsBffError(response, "Unable to load scheduled slots."));
          return;
        }
        const data = (await response.json()) as AdminSlotListResponse;
        setSlots(data.items);
      } catch {
        setErrorMessage("Network error while loading scheduled slots.");
      } finally {
        setIsLoadingSlots(false);
      }
    },
    [handleSessionExpired, slotTypeFilter],
  );

  useEffect(() => {
    if (typeof window === "undefined") {
      return;
    }
    const tabParam = new URLSearchParams(window.location.search).get("tab");
    if (tabParam === "collections" || tabParam === "slots" || tabParam === "deliveries") {
      setActiveTab(tabParam);
    }
  }, []);

  useEffect(() => {
    void loadSlots(slotTypeFilter);
  }, [loadSlots, slotTypeFilter]);

  return (
    <div className="space-y-6">
      <Card className="p-6 sm:p-8">
        <AdminPortalHeader
          user={user}
          showLogout={false}
          title="Fulfilment & Dispatch"
          subtitle="Manage delivery route dispatch and completion, verify Click & Collect handovers, and monitor scheduled slot capacities."
        />

        <div className="mt-5 flex flex-wrap items-center justify-between gap-3">
          <div role="tablist" aria-label="Fulfilment views" className="flex flex-wrap gap-2">
            {(
              [
                ["deliveries", "Delivery Manifest"],
                ["collections", "Click & Collect"],
                ["slots", "Scheduled Slots"],
              ] as const
            ).map(([tabKey, label]) => {
              const selected = activeTab === tabKey;
              return (
                <button
                  key={tabKey}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  onClick={() => {
                    setActiveTab(tabKey);
                    setErrorMessage(null);
                    setStatusMessage(null);
                  }}
                  className={
                    selected
                      ? "rounded-lg bg-brand-700 px-3.5 py-2 text-sm font-semibold text-white"
                      : "rounded-lg border border-stone-300 bg-white px-3.5 py-2 text-sm font-semibold text-stone-700 hover:bg-stone-50"
                  }
                >
                  {label}
                </button>
              );
            })}
          </div>

          <Link
            href="/admin/orders"
            className="inline-flex min-h-10 items-center justify-center rounded-lg border border-stone-300 bg-white px-3.5 py-2 text-sm font-semibold text-stone-900 hover:bg-stone-50"
          >
            Orders &amp; Picking
          </Link>
        </div>

        {statusMessage ? (
          <div
            role="status"
            className="mt-4 rounded-lg border border-brand-200 bg-brand-50 px-4 py-3 text-sm font-medium text-brand-900"
          >
            {statusMessage}
          </div>
        ) : null}

        {errorMessage ? (
          <div
            role="alert"
            className="mt-4 rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800"
          >
            {errorMessage}
          </div>
        ) : null}

        <div className="mt-6">
          {activeTab === "deliveries" ? (
            <DeliveryManifestPanel
              slots={slots}
              onStatusMessage={setStatusMessage}
              onErrorMessage={setErrorMessage}
              onSessionExpired={handleSessionExpired}
            />
          ) : null}

          {activeTab === "collections" ? (
            <CollectionsDeskPanel
              slots={slots}
              onStatusMessage={setStatusMessage}
              onErrorMessage={setErrorMessage}
              onSessionExpired={handleSessionExpired}
            />
          ) : null}

          {activeTab === "slots" ? (
            <SlotsPanel
              slots={slots}
              isLoading={isLoadingSlots}
              userRole={user.role}
              typeFilter={slotTypeFilter}
              onTypeFilterChange={(nextType) => setSlotTypeFilter(nextType)}
              onRefresh={() => void loadSlots(slotTypeFilter)}
              onStatusMessage={setStatusMessage}
              onErrorMessage={setErrorMessage}
              onSessionExpired={handleSessionExpired}
            />
          ) : null}
        </div>
      </Card>
    </div>
  );
}
