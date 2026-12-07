import type { Metadata } from "next";
import { AdminPortalShell } from "@/components/admin/admin-portal-shell";
import { renderAdminSessionGate } from "@/components/admin/admin-session-gate";
import { AdminOrdersWorkspace } from "@/components/admin/orders/admin-orders-workspace";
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
      <AdminOrdersWorkspace user={session.user} />
    </AdminPortalShell>
  );
}
