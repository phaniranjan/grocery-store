import type { Metadata } from "next";
import { AdminPlaceholderWorkspace } from "@/components/admin/admin-placeholder-workspace";
import { AdminPortalShell } from "@/components/admin/admin-portal-shell";
import { renderAdminSessionGate } from "@/components/admin/admin-session-gate";
import { MANAGER_ROLES } from "@/lib/auth/roles";
import { getAdminSessionUser } from "@/lib/auth/server-session";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Operational Reports",
};

export default async function AdminReportsPage() {
  const session = await getAdminSessionUser({ allowedRoles: MANAGER_ROLES });

  if (session.status !== "authenticated") {
    return renderAdminSessionGate(session, {
      returnTo: "/admin/reports",
      requiredRoleLabel: "Store Manager or System Admin",
    });
  }

  return (
    <AdminPortalShell user={session.user}>
      <AdminPlaceholderWorkspace
        title="Operational Reports"
        subtitle="Inspect verified sales, VAT breakdowns, DRS summaries, and fulfilment metrics."
        requiredRolesLabel="Store Manager, System Admin"
        plannedCapabilities={[
          "Generate daily and weekly VAT and DRS reconciliation summaries",
          "Review stock shrinkage, substitutions, and waste write-off totals",
          "Export audit-backed operational reports once reporting APIs are added",
        ]}
      />
    </AdminPortalShell>
  );
}
