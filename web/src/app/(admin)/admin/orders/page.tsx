import type { Metadata } from "next";
import { AdminPlaceholderWorkspace } from "@/components/admin/admin-placeholder-workspace";
import { AdminPortalShell } from "@/components/admin/admin-portal-shell";
import { renderAdminSessionGate } from "@/components/admin/admin-session-gate";
import { STAFF_PORTAL_ROLES } from "@/lib/auth/roles";
import { getAdminSessionUser } from "@/lib/auth/server-session";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Orders & Picking Queue",
};

export default async function AdminOrdersPage() {
  const session = await getAdminSessionUser({ allowedRoles: STAFF_PORTAL_ROLES });

  if (session.status !== "authenticated") {
    return renderAdminSessionGate(session, {
      returnTo: "/admin/orders",
      requiredRoleLabel: "Picker Staff, Store Manager, or System Admin",
    });
  }

  return (
    <AdminPortalShell user={session.user}>
      <AdminPlaceholderWorkspace
        title="Orders & Picking Queue"
        subtitle="Inspect active customer orders, manage item substitutions, and progress picking statuses."
        requiredRolesLabel="Picker Staff, Store Manager, System Admin"
        plannedCapabilities={[
          "Filter incoming orders by slot window and fulfilment status",
          "Record item substitutions and packing notes during picking",
          "Transition picking statuses with store-manager-only cancellation controls",
        ]}
      />
    </AdminPortalShell>
  );
}
