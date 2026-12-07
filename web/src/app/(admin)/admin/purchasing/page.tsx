import type { Metadata } from "next";
import { AdminPortalShell } from "@/components/admin/admin-portal-shell";
import { AdminPurchasingWorkspace } from "@/components/admin/purchasing/admin-purchasing-workspace";
import { renderAdminSessionGate } from "@/components/admin/admin-session-gate";
import { MANAGER_ROLES } from "@/lib/auth/roles";
import { getAdminSessionUser } from "@/lib/auth/server-session";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Purchasing & Receiving",
};

export default async function AdminPurchasingPage() {
  const session = await getAdminSessionUser({ allowedRoles: MANAGER_ROLES });

  if (session.status !== "authenticated") {
    return renderAdminSessionGate(session, {
      returnTo: "/admin/purchasing",
      requiredRoleLabel: "Store Manager or System Admin",
    });
  }

  return (
    <AdminPortalShell user={session.user}>
      <AdminPurchasingWorkspace user={session.user} />
    </AdminPortalShell>
  );
}
