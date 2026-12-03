import Link from "next/link";
import { AdminPortalHeader, renderAdminSessionGate } from "@/components/admin/admin-session-gate";
import { Card } from "@/components/ui/card";
import { getAdminSessionUser } from "@/lib/auth/server-session";

export const dynamic = "force-dynamic";

export default async function AdminHomePage() {
  const session = await getAdminSessionUser();

  if (session.status !== "authenticated") {
    return renderAdminSessionGate(session);
  }

  return (
    <div className="mx-auto max-w-4xl space-y-6 px-4 py-12 sm:px-6">
      <Card className="p-6 sm:p-8">
        <AdminPortalHeader
          user={session.user}
          title="Grocery Store Admin &amp; Picking Portal"
          subtitle="Protected via encrypted server-managed session cookies, automatic refresh rotation, and role verification against /api/v1/auth/me."
        />

        <div className="mt-6 grid gap-4 sm:grid-cols-2">
          <div className="rounded-xl border border-stone-200 bg-stone-50/70 p-5">
            <h2 className="text-base font-bold text-stone-900">Inventory &amp; Stock-Take</h2>
            <p className="mt-1.5 text-sm text-stone-600">
              Review on-hand vs. reserved balances, log restocks or shrinkage, inspect
              ledger movements, and run atomic CSV stock-takes.
            </p>
            <div className="mt-4">
              <Link
                href="/admin/inventory"
                className="inline-flex min-h-11 items-center justify-center rounded-lg bg-brand-600 px-4 py-2 text-sm font-semibold text-white shadow-sm hover:bg-brand-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2"
              >
                Open Inventory Workspace
              </Link>
            </div>
          </div>
        </div>
      </Card>
    </div>
  );
}
