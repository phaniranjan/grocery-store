"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { AdminPortalHeader } from "@/components/admin/admin-session-gate";
import { PurchaseOrdersPanel } from "@/components/admin/purchasing/purchase-orders-panel";
import {
  parsePurchasingBffError,
  type AdminCatalogueProductOption,
} from "@/components/admin/purchasing/purchasing-helpers";
import { SuppliersPanel } from "@/components/admin/purchasing/suppliers-panel";
import { Card } from "@/components/ui/card";
import type { AuthenticatedUser } from "@/lib/auth/roles";
import type {
  PurchaseOrderDetailResponse,
  SupplierListResponse,
  SupplierSummaryResponse,
} from "@/lib/purchasing/types";

type PurchasingTab = "purchase-orders" | "suppliers";

export interface AdminPurchasingWorkspaceProps {
  user: AuthenticatedUser;
}

export function AdminPurchasingWorkspace({ user }: AdminPurchasingWorkspaceProps) {
  const router = useRouter();
  const routerRef = useRef(router);
  routerRef.current = router;

  const [activeTab, setActiveTab] = useState<PurchasingTab>("purchase-orders");
  const [suppliers, setSuppliers] = useState<SupplierSummaryResponse[]>([]);
  const [products, setProducts] = useState<AdminCatalogueProductOption[]>([]);
  const [isLoadingSuppliers, setIsLoadingSuppliers] = useState(true);
  const [selectedPoId, setSelectedPoId] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const handleSessionExpired = useCallback(() => {
    routerRef.current.replace("/admin/login?reason=session_expired");
  }, []);

  const loadReferenceData = useCallback(async () => {
    setIsLoadingSuppliers(true);
    setErrorMessage(null);
    try {
      const [supResp, prodResp] = await Promise.all([
        fetch("/api/admin/purchasing/suppliers?limit=100&offset=0", {
          method: "GET",
          credentials: "same-origin",
        }),
        fetch("/api/admin/catalogue/products?limit=100&offset=0", {
          method: "GET",
          credentials: "same-origin",
        }),
      ]);
      if (supResp.status === 401 || prodResp.status === 401) {
        handleSessionExpired();
        return;
      }
      if (!supResp.ok) {
        setErrorMessage(await parsePurchasingBffError(supResp, "Unable to load suppliers."));
        return;
      }
      const supData = (await supResp.json()) as SupplierListResponse;
      setSuppliers(supData.items);

      if (prodResp.ok) {
        const prodData = (await prodResp.json()) as { items?: AdminCatalogueProductOption[] };
        setProducts(Array.isArray(prodData.items) ? prodData.items : []);
      }
    } catch {
      setErrorMessage("Network error while loading purchasing data.");
    } finally {
      setIsLoadingSuppliers(false);
    }
  }, [handleSessionExpired]);

  useEffect(() => {
    void loadReferenceData();
  }, [loadReferenceData]);

  async function handleDraftPoFromSupplier(supplierId: string) {
    setErrorMessage(null);
    try {
      const response = await fetch("/api/admin/purchasing/purchase-orders/from-low-stock", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ supplier_id: supplierId }),
      });
      if (response.status === 401) {
        handleSessionExpired();
        return;
      }
      if (!response.ok) {
        setErrorMessage(
          await parsePurchasingBffError(
            response,
            "Unable to generate low-stock draft purchase order.",
          ),
        );
        return;
      }
      const created = (await response.json()) as PurchaseOrderDetailResponse;
      setSelectedPoId(created.id);
      setActiveTab("purchase-orders");
      await loadReferenceData();
    } catch {
      setErrorMessage("Network error while generating low-stock purchase order.");
    }
  }

  return (
    <div className="space-y-6">
      <Card className="p-6 sm:p-8">
        <AdminPortalHeader
          user={user}
          showLogout={false}
          title="Purchasing & Receiving"
          subtitle="Manage grocery suppliers, costed purchase orders, low-stock replenishment drafts, physical goods receipts (GRN), and short-delivery closures."
        />

        <div className="mt-5 flex flex-wrap items-center justify-between gap-3">
          <div role="tablist" aria-label="Purchasing views" className="flex flex-wrap gap-2">
            {(
              [
                ["purchase-orders", "Purchase Orders"],
                ["suppliers", "Suppliers & Costs"],
              ] as const
            ).map(([tabKey, label]) => {
              const selected = activeTab === tabKey;
              return (
                <button
                  key={tabKey}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  onClick={() => setActiveTab(tabKey)}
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

          <div className="flex flex-wrap gap-2">
            <Link
              href="/admin/reports"
              className="inline-flex min-h-10 items-center justify-center rounded-lg border border-stone-300 bg-white px-3.5 py-2 text-sm font-semibold text-stone-900 hover:bg-stone-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
            >
              Low-Stock Report
            </Link>
            <Link
              href="/admin/inventory"
              className="inline-flex min-h-10 items-center justify-center rounded-lg border border-stone-300 bg-white px-3.5 py-2 text-sm font-semibold text-stone-900 hover:bg-stone-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
            >
              Inventory Ledger
            </Link>
          </div>
        </div>

        {errorMessage ? (
          <div
            role="alert"
            className="mt-4 rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800"
          >
            {errorMessage}
          </div>
        ) : null}

        <div className="mt-6">
          {activeTab === "purchase-orders" ? (
            <PurchaseOrdersPanel
              suppliers={suppliers}
              products={products}
              selectedPoId={selectedPoId}
              onSelectPoId={setSelectedPoId}
              onRefreshSuppliers={loadReferenceData}
              onSessionExpired={handleSessionExpired}
            />
          ) : (
            <SuppliersPanel
              products={products}
              suppliers={suppliers}
              isLoadingSuppliers={isLoadingSuppliers}
              onRefreshSuppliers={loadReferenceData}
              onDraftPoFromLowStock={handleDraftPoFromSupplier}
              onSessionExpired={handleSessionExpired}
            />
          )}
        </div>
      </Card>
    </div>
  );
}
