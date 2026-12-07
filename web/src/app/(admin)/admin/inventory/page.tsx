import type { Metadata } from "next";
import { AdminPortalShell } from "@/components/admin/admin-portal-shell";
import { renderAdminSessionGate } from "@/components/admin/admin-session-gate";
import { AdminInventoryWorkspace } from "@/components/admin/inventory/admin-inventory-workspace";
import { PICKER_ROLES } from "@/lib/auth/roles";
import { getAdminSessionUser } from "@/lib/auth/server-session";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Inventory & Stock-Take",
};

export default async function AdminInventoryPage() {
  const session = await getAdminSessionUser({ allowedRoles: PICKER_ROLES });

  if (session.status !== "authenticated") {
    return renderAdminSessionGate(session, {
      returnTo: "/admin/inventory",
      requiredRoleLabel: "Picker Staff, Store Manager, or System Admin",
    });
  }

  return (
    <AdminPortalShell user={session.user}>
      <AdminInventoryWorkspace user={session.user} />
    </AdminPortalShell>
  );
}
