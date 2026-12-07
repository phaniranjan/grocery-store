import type { Metadata } from "next";
import { AdminPlaceholderWorkspace } from "@/components/admin/admin-placeholder-workspace";
import { AdminPortalShell } from "@/components/admin/admin-portal-shell";
import { renderAdminSessionGate } from "@/components/admin/admin-session-gate";
import { MANAGER_ROLES } from "@/lib/auth/roles";
import { getAdminSessionUser } from "@/lib/auth/server-session";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Refunds & Adjustments",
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
      <AdminPlaceholderWorkspace
        title="Refunds & Adjustments"
        subtitle="Review customer refund requests, substitution credits, and Stripe reconciliation."
        requiredRolesLabel="Store Manager, System Admin"
        plannedCapabilities={[
          "Inspect pending and settled refund records per order",
          "Authorize partial or full refunds with audit reason tracking",
          "Investigate payment reconciliation alerts",
        ]}
      />
    </AdminPortalShell>
  );
}
