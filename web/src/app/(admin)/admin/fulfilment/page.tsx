import type { Metadata } from "next";
import { AdminPortalShell } from "@/components/admin/admin-portal-shell";
import { renderAdminSessionGate } from "@/components/admin/admin-session-gate";
import { AdminFulfilmentWorkspace } from "@/components/admin/fulfilment/admin-fulfilment-workspace";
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
      <AdminFulfilmentWorkspace user={session.user} />
    </AdminPortalShell>
  );
}
