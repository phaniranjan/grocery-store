import type { Metadata } from "next";
import { AdminPlaceholderWorkspace } from "@/components/admin/admin-placeholder-workspace";
import { AdminPortalShell } from "@/components/admin/admin-portal-shell";
import { renderAdminSessionGate } from "@/components/admin/admin-session-gate";
import { MANAGER_ROLES } from "@/lib/auth/roles";
import { getAdminSessionUser } from "@/lib/auth/server-session";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Catalogue Management",
};

export default async function AdminCataloguePage() {
  const session = await getAdminSessionUser({ allowedRoles: MANAGER_ROLES });

  if (session.status !== "authenticated") {
    return renderAdminSessionGate(session, {
      returnTo: "/admin/catalogue",
      requiredRoleLabel: "Store Manager or System Admin",
    });
  }

  return (
    <AdminPortalShell user={session.user}>
      <AdminPlaceholderWorkspace
        title="Catalogue Management"
        subtitle="Manage store departments, SKUs, retail pricing, Irish VAT rates, and DRS deposits."
        requiredRolesLabel="Store Manager, System Admin"
        plannedCapabilities={[
          "Create and archive store categories and retail SKUs",
          "Maintain unit/weighted pricing, VAT classifications, and DRS eligibility",
          "Review inactive and seasonal storefront listings",
        ]}
      />
    </AdminPortalShell>
  );
}
