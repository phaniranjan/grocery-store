import Link from "next/link";
import { redirect } from "next/navigation";
import { AdminLogoutButton } from "@/components/admin/admin-logout-button";
import { AdminSessionRecovery } from "@/components/admin/admin-session-recovery";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { getAdminSessionUser } from "@/lib/auth/server-session";

export const dynamic = "force-dynamic";

export default async function AdminHomePage() {
  const session = await getAdminSessionUser();

  if (session.status === "unauthenticated") {
    redirect("/admin/login");
  }

  if (session.status === "needs_refresh") {
    return <AdminSessionRecovery />;
  }

  if (session.status === "forbidden") {
    return (
      <div className="mx-auto max-w-2xl px-4 py-12 sm:px-6">
        <Card className="p-6 sm:p-8">
          <Badge tone="amber">Access Restricted</Badge>
          <h1 className="mt-3 text-2xl font-bold tracking-tight text-stone-900">
            Access Denied
          </h1>
          <p className="mt-2 text-sm text-stone-700">
            Signed in as <span className="font-medium">{session.user.email}</span>{" "}
            ({session.user.role}), but a STORE_MANAGER or ADMIN role is required to
            access the Admin Portal.
          </p>
          <div className="mt-6 flex flex-wrap items-center gap-3">
            <AdminLogoutButton />
            <Link
              href="/"
              className="inline-flex min-h-11 items-center justify-center rounded-lg border border-stone-300 bg-white px-5 py-2.5 text-sm font-semibold text-stone-900 hover:bg-stone-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2"
            >
              Return to Storefront
            </Link>
          </div>
        </Card>
      </div>
    );
  }

  if (session.status === "error") {
    return (
      <div className="mx-auto max-w-2xl px-4 py-12 sm:px-6">
        <Card className="p-6 sm:p-8">
          <Badge tone="amber">Service Unavailable</Badge>
          <h1 className="mt-3 text-2xl font-bold tracking-tight text-stone-900">
            Unable to verify admin session
          </h1>
          <p className="mt-2 text-sm text-stone-700">{session.message}</p>
          <div className="mt-6">
            <Link
              href="/admin/login"
              className="inline-flex min-h-11 items-center justify-center rounded-lg bg-brand-600 px-5 py-2.5 text-sm font-semibold text-white shadow-sm hover:bg-brand-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2"
            >
              Back to Staff Sign In
            </Link>
          </div>
        </Card>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-4xl px-4 py-12 sm:px-6">
      <Card className="p-6 sm:p-8">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="flex flex-wrap items-center gap-3">
            <Badge tone="brand">{session.user.role}</Badge>
            <span className="text-sm font-medium text-stone-700">
              {session.user.email}
            </span>
          </div>
          <AdminLogoutButton />
        </div>
        <h1 className="mt-4 text-2xl font-bold tracking-tight text-stone-900">
          Grocery Store Admin &amp; Picking Portal
        </h1>
        <p className="mt-2 text-sm text-stone-700">
          Protected via encrypted server-managed session cookies, automatic
          refresh rotation, and role verification against{" "}
          <code>/api/v1/auth/me</code>.
        </p>
      </Card>
    </div>
  );
}
