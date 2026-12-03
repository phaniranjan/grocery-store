import type { Metadata } from "next";
import { redirect } from "next/navigation";
import { AdminLoginForm } from "@/components/admin/admin-login-form";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { getAdminSessionUser } from "@/lib/auth/server-session";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Staff Sign In",
};

export default async function AdminLoginPage() {
  const session = await getAdminSessionUser();
  if (session.status === "authenticated") {
    redirect("/admin");
  }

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
          <AdminLoginForm />
        </div>
      </Card>
    </div>
  );
}
