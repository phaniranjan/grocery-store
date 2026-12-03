import type { Metadata } from "next";
import { AdminLoginForm } from "@/components/admin/admin-login-form";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { getApiBaseUrl } from "@/lib/env";

export const metadata: Metadata = {
  title: "Staff Sign In",
};

export default function AdminLoginPage() {
  const apiBaseUrl = getApiBaseUrl();

  return (
    <div className="mx-auto flex max-w-md flex-col px-4 py-12 sm:px-6 sm:py-16">
      <Card className="p-6 sm:p-8">
        <div className="space-y-2">
          <Badge tone="amber">Admin Route Group</Badge>
          <h1 className="text-2xl font-bold tracking-tight text-stone-900">
            Store operations sign in
          </h1>
          <p className="text-sm text-stone-600">
            Placeholder sign-in shell. Requests will connect via the typed
            OpenAPI authentication client generated in Cycle 1.5.2.
          </p>
        </div>

        <div className="mt-6">
          <AdminLoginForm apiBaseUrl={apiBaseUrl} />
        </div>
      </Card>
    </div>
  );
}
