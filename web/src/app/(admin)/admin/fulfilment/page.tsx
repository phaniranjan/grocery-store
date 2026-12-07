import type { Metadata } from "next";
import { AdminPlaceholderWorkspace } from "@/components/admin/admin-placeholder-workspace";
import { AdminPortalShell } from "@/components/admin/admin-portal-shell";
import { renderAdminSessionGate } from "@/components/admin/admin-session-gate";
import { STAFF_PORTAL_ROLES } from "@/lib/auth/roles";
import { getAdminSessionUser } from "@/lib/auth/server-session";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Fulfilment & Dispatch",
};

export default async function AdminFulfilmentPage() {
  const session = await getAdminSessionUser({ allowedRoles: STAFF_PORTAL_ROLES });

  if (session.status !== "authenticated") {
    return renderAdminSessionGate(session, {
      returnTo: "/admin/fulfilment",
      requiredRoleLabel: "Picker Staff, Store Manager, or System Admin",
    });
  }

  return (
    <AdminPortalShell user={session.user}>
      <AdminPlaceholderWorkspace
        title="Fulfilment & Dispatch"
        subtitle="Coordinate delivery runs, collection desk handovers, and slot capacities."
        requiredRolesLabel="Picker Staff, Store Manager, System Admin"
        plannedCapabilities={[
          "Monitor home delivery and store collection manifests by slot",
          "Mark orders out for delivery, ready for collection, or delivered",
          "Configure recurring slot templates and daily capacity overrides",
        ]}
      />
    </AdminPortalShell>
  );
}
