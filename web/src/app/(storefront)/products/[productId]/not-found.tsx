import Link from "next/link";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";

export default function ProductNotFoundPage() {
  return (
    <div className="mx-auto max-w-2xl px-4 py-12 sm:px-6">
      <Card className="p-6 sm:p-8">
        <Badge tone="neutral">Not Found</Badge>
        <h1 className="mt-3 text-2xl font-bold tracking-tight text-stone-900">
          Product not available
        </h1>
        <p className="mt-2 text-sm text-stone-700">
          This product could not be found or is no longer active in our store catalogue.
        </p>
        <div className="mt-6">
          <Link
            href="/catalogue"
            className="inline-flex min-h-11 items-center justify-center rounded-lg bg-brand-600 px-5 py-2.5 text-sm font-semibold text-white shadow-sm hover:bg-brand-700"
          >
            Browse Store Catalogue
          </Link>
        </div>
      </Card>
    </div>
  );
}
