import Link from "next/link";
import { AdminPortalShell } from "@/components/admin/admin-portal-shell";
import { renderAdminSessionGate } from "@/components/admin/admin-session-gate";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import {
  formatRoleLabel,
  getPermittedAdminNavItems,
  STAFF_PORTAL_ROLES,
} from "@/lib/auth/roles";
import { getAdminSessionUser } from "@/lib/auth/server-session";

export const dynamic = "force-dynamic";

const ROLE_SUMMARY: Record<string, string> = {
  PICKER_STAFF:
    "View picking orders, check live stock availability (read-only), and manage daily fulfilment workflows.",
  STORE_MANAGER:
    "Manage store catalogue, adjust stock and run CSV stock-takes, review refunds, promotions, and operational reports.",
  ADMIN:
    "Full operational governance across store operations, staff account administration, and system settings.",
};

export default async function AdminHomePage() {
  const session = await getAdminSessionUser({ allowedRoles: STAFF_PORTAL_ROLES });

  if (session.status !== "authenticated") {
    return renderAdminSessionGate(session, {
      returnTo: "/admin",
      requiredRoleLabel: "Picker Staff, Store Manager, or System Admin",
    });
  }

  const permittedModules = getPermittedAdminNavItems(session.user.role).filter(
    (item) => item.id !== "dashboard",
  );
  const roleLabel = formatRoleLabel(session.user.role);
  const roleSummary =
    ROLE_SUMMARY[session.user.role] ??
    "Access permitted store operations modules based on your assigned role.";

  return (
    <AdminPortalShell user={session.user}>
      <div className="space-y-6">
        <Card className="p-6 sm:p-8">
          <div className="flex flex-wrap items-center gap-2.5">
            <Badge tone="brand">{roleLabel}</Badge>
            <span className="text-sm font-medium text-stone-700">{session.user.email}</span>
          </div>
          <h1 className="mt-3 text-2xl font-bold tracking-tight text-stone-900">
            Grocery Store Operations Portal
          </h1>
          <p className="mt-1.5 text-sm text-stone-600">{roleSummary}</p>
        </Card>

        <section aria-labelledby="permitted-modules-heading" className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2
              id="permitted-modules-heading"
              className="text-lg font-bold tracking-tight text-stone-900"
            >
              Permitted operational workspaces
            </h2>
            <span className="text-xs font-medium text-stone-500">
              {permittedModules.length} modules enabled for {roleLabel}
            </span>
          </div>

          <div className="grid gap-4 sm:grid-cols-2">
            {permittedModules.map((item) => {
              const isReadOnlyPicker =
                session.user.role === "PICKER_STAFF" && Boolean(item.readOnlyForPicker);
              return (
                <Card key={item.id} className="flex flex-col justify-between p-5">
                  <div>
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <h3 className="text-base font-bold text-stone-900">{item.label}</h3>
                      {isReadOnlyPicker ? (
                        <Badge tone="neutral">Read-Only Access</Badge>
                      ) : item.implemented ? (
                        <Badge tone="brand">Live Module</Badge>
                      ) : (
                        <Badge tone="amber">Protected Scaffold</Badge>
                      )}
                    </div>
                    <p className="mt-1.5 text-sm text-stone-600">{item.description}</p>
                  </div>
                  <div className="mt-4">
                    <Link
                      href={item.href}
                      className="inline-flex min-h-10 items-center justify-center rounded-lg border border-stone-300 bg-white px-4 py-2 text-sm font-semibold text-stone-900 hover:bg-stone-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2"
                    >
                      Open {item.label}
                    </Link>
                  </div>
                </Card>
              );
            })}
          </div>
        </section>
      </div>
    </AdminPortalShell>
  );
}
