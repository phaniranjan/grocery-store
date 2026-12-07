import type { Metadata } from "next";
import { AdminPlaceholderWorkspace } from "@/components/admin/admin-placeholder-workspace";
import { AdminPortalShell } from "@/components/admin/admin-portal-shell";
import { renderAdminSessionGate } from "@/components/admin/admin-session-gate";
import { ADMIN_ONLY_ROLES } from "@/lib/auth/roles";
import { getAdminSessionUser } from "@/lib/auth/server-session";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Staff Management",
};

export default async function AdminStaffPage() {
  const session = await getAdminSessionUser({ allowedRoles: ADMIN_ONLY_ROLES });

  if (session.status !== "authenticated") {
    return renderAdminSessionGate(session, {
      returnTo: "/admin/staff",
      requiredRoleLabel: "System Admin",
    });
  }

  return (
    <AdminPortalShell user={session.user}>
      <AdminPlaceholderWorkspace
        title="Staff Management"
        subtitle="Provision staff accounts, assign operational roles, and audit account status."
        requiredRolesLabel="System Admin"
        plannedCapabilities={[
          "Onboard Picker Staff, Store Manager, and System Admin accounts",
          "Activate, deactivate, or update role assignments with audit logging",
          "Review staff access and session revocation events",
        ]}
      />
    </AdminPortalShell>
  );
}
