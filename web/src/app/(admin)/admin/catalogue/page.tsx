import type { Metadata } from "next";
import { AdminPortalShell } from "@/components/admin/admin-portal-shell";
import { AdminCatalogueWorkspace } from "@/components/admin/catalogue/admin-catalogue-workspace";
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
      <AdminCatalogueWorkspace user={session.user} />
    </AdminPortalShell>
  );
}
