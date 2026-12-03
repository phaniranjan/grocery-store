import type { Metadata } from "next";
import { redirect } from "next/navigation";
import {
  AdminLoginForm,
  type AdminLoginFormProps,
} from "@/components/admin/admin-login-form";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { getAdminSessionUser } from "@/lib/auth/server-session";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Staff Sign In",
};

function resolveReasonNotice(reason?: string): AdminLoginFormProps["initialNotice"] {
  if (reason === "session_expired") {
    return {
      tone: "warning",
      message: "Your session expired or was revoked. Please sign in again.",
    };
  }
  if (reason === "signed_out") {
    return {
      tone: "info",
      message: "You have signed out of the Admin Portal.",
    };
  }
  return undefined;
}

export default async function AdminLoginPage({
  searchParams,
}: {
  searchParams?: Promise<{ reason?: string }>;
}) {
  const session = await getAdminSessionUser();
  if (session.status === "authenticated") {
    redirect("/admin");
  }

  const resolvedParams = searchParams ? await searchParams : undefined;
  const initialNotice = resolveReasonNotice(resolvedParams?.reason);

  return (
    <div className="mx-auto flex max-w-md flex-col px-4 py-12 sm:px-6 sm:py-16">
      <Card className="p-6 sm:p-8">
        <div className="space-y-2">
          <Badge tone="amber">Admin Route Group</Badge>
          <h1 className="text-2xl font-bold tracking-tight text-stone-900">
            Store operations sign in
          </h1>
          <p className="text-sm text-stone-600">
            Sign in with a Store Manager or Admin account to access the Grocery
            Store Operations Portal.
          </p>
        </div>

        <div className="mt-6">
          <AdminLoginForm initialNotice={initialNotice} />
        </div>
      </Card>
    </div>
  );
}
