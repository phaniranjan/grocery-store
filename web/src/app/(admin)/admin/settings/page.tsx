import type { Metadata } from "next";
import { AdminPlaceholderWorkspace } from "@/components/admin/admin-placeholder-workspace";
import { AdminPortalShell } from "@/components/admin/admin-portal-shell";
import { renderAdminSessionGate } from "@/components/admin/admin-session-gate";
import { ADMIN_ONLY_ROLES } from "@/lib/auth/roles";
import { getAdminSessionUser } from "@/lib/auth/server-session";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Store Settings",
};

export default async function AdminSettingsPage() {
  const session = await getAdminSessionUser({ allowedRoles: ADMIN_ONLY_ROLES });

  if (session.status !== "authenticated") {
    return renderAdminSessionGate(session, {
      returnTo: "/admin/settings",
      requiredRoleLabel: "System Admin",
    });
  }

  return (
    <AdminPortalShell user={session.user}>
      <AdminPlaceholderWorkspace
        title="Store Settings"
        subtitle="Manage store operational defaults, cancellation cutoffs, and system audit governance."
        requiredRolesLabel="System Admin"
        plannedCapabilities={[
          "Review fulfilment cutoff windows and delivery charge thresholds",
          "Configure notification and reconciliation alerting policies",
          "Inspect immutable system audit trails once audit-log endpoints are exposed",
        ]}
      />
    </AdminPortalShell>
  );
}
