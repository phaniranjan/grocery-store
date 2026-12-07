import type { Metadata } from "next";
import { AdminPlaceholderWorkspace } from "@/components/admin/admin-placeholder-workspace";
import { AdminPortalShell } from "@/components/admin/admin-portal-shell";
import { renderAdminSessionGate } from "@/components/admin/admin-session-gate";
import { MANAGER_ROLES } from "@/lib/auth/roles";
import { getAdminSessionUser } from "@/lib/auth/server-session";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Promotions & Vouchers",
};

export default async function AdminPromotionsPage() {
  const session = await getAdminSessionUser({ allowedRoles: MANAGER_ROLES });

  if (session.status !== "authenticated") {
    return renderAdminSessionGate(session, {
      returnTo: "/admin/promotions",
      requiredRoleLabel: "Store Manager or System Admin",
    });
  }

  return (
    <AdminPortalShell user={session.user}>
      <AdminPlaceholderWorkspace
        title="Promotions & Vouchers"
        subtitle="Configure promotional campaigns, multi-buy offers, and discount codes."
        requiredRolesLabel="Store Manager, System Admin"
        plannedCapabilities={[
          "Create percentage, fixed-amount, and multi-buy promotional rules",
          "Manage active campaign schedules and redemption limits",
          "Review voucher usage alongside checkout pricing",
        ]}
      />
    </AdminPortalShell>
  );
}
