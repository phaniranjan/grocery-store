import Link from "next/link";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";

export default function AdminHomePage() {
  return (
    <div className="mx-auto max-w-4xl px-4 py-12 sm:px-6">
      <Card className="p-6 sm:p-8">
        <Badge tone="amber">Store Operations Shell</Badge>
        <h1 className="mt-3 text-2xl font-bold tracking-tight text-stone-900">
          Grocery Store Admin &amp; Picking Portal
        </h1>
        <p className="mt-2 text-sm text-stone-700">
          Dedicated route group for catalogue management, picking workflows,
          delivery manifests, and financial reporting. Sign in to continue once
          API authentication bindings are generated.
        </p>
        <div className="mt-6">
          <Link
            href="/admin/login"
            className="inline-flex min-h-11 items-center justify-center rounded-lg bg-brand-600 px-5 py-2.5 text-sm font-semibold text-white shadow-sm hover:bg-brand-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2"
          >
            Go to Staff Sign In
          </Link>
        </div>
      </Card>
    </div>
  );
}
