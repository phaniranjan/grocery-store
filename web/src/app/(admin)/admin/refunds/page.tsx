import type { Metadata } from "next";
import { AdminPortalShell } from "@/components/admin/admin-portal-shell";
import { AdminRefundsWorkspace } from "@/components/admin/refunds/admin-refunds-workspace";
import { renderAdminSessionGate } from "@/components/admin/admin-session-gate";
import { MANAGER_ROLES } from "@/lib/auth/roles";
import { getAdminSessionUser } from "@/lib/auth/server-session";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Refunds & Returns",
};

export default async function AdminRefundsPage() {
  const session = await getAdminSessionUser({ allowedRoles: MANAGER_ROLES });

  if (session.status !== "authenticated") {
    return renderAdminSessionGate(session, {
      returnTo: "/admin/refunds",
      requiredRoleLabel: "Store Manager or System Admin",
    });
  }

  return (
    <AdminPortalShell user={session.user}>
      <AdminRefundsWorkspace user={session.user} />
    </AdminPortalShell>
  );
}
