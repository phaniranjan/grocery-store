import Link from "next/link";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";

export default function StorefrontHomePage() {
  return (
    <div className="mx-auto max-w-6xl space-y-12 px-4 py-10 sm:px-6 sm:py-14">
      <section className="grid gap-8 lg:grid-cols-[1.15fr_0.85fr] lg:items-center">
        <div className="space-y-6">
          <Badge tone="brand">Storefront Preview · Ireland</Badge>

          <div className="space-y-4">
            <h1 className="text-4xl font-bold tracking-tight text-stone-900 sm:text-5xl">
              Fresh groceries, delivered to your door.
            </h1>
            <p className="max-w-2xl text-lg text-stone-700">
              Browse everyday essentials and choose home delivery or store
              collection.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            <Link
              href="/catalogue"
              className="inline-flex min-h-11 items-center justify-center rounded-lg bg-brand-600 px-5 py-2.5 text-sm font-semibold text-white shadow-sm hover:bg-brand-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2"
            >
              Browse Catalogue
            </Link>
            <a
              href="#fulfilment-options"
              className="inline-flex min-h-11 items-center justify-center rounded-lg border border-stone-300 bg-white px-5 py-2.5 text-sm font-semibold text-stone-900 hover:bg-stone-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2"
            >
              Explore fulfilment options
            </a>
            <Link
              href="/admin/login"
              className="inline-flex min-h-11 items-center justify-center rounded-lg border border-stone-300 bg-white px-5 py-2.5 text-sm font-semibold text-stone-900 hover:bg-stone-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2"
            >
              Store operations portal
            </Link>
          </div>
        </div>

        <Card className="overflow-hidden border-stone-200 bg-white p-6">
          <div className="space-y-4">
            <div className="flex items-center justify-between gap-2">
              <span className="text-sm font-semibold text-stone-900">
                Storefront Preview
              </span>
              <Badge tone="neutral">Shell Only</Badge>
            </div>

            <div className="grid gap-4 sm:grid-cols-2">
              <div className="rounded-xl border border-stone-200 bg-brand-50 p-4">
                <div className="mb-3 flex h-24 items-center justify-center rounded-lg bg-white/80">
                  <svg
                    aria-hidden="true"
                    viewBox="0 0 80 64"
                    className="h-14 w-16 text-brand-600"
                    fill="none"
                  >
                    <path
                      d="M20 42c0-11 9-20 20-20s20 9 20 20H20Z"
                      fill="currentColor"
                      fillOpacity="0.16"
                      stroke="currentColor"
                      strokeWidth="2.5"
                    />
                    <path
                      d="M34 22c0-5 4-9 9-9 0 5-4 9-9 9Zm11 2c2-4 7-6 11-5-1 5-6 7-11 5Z"
                      stroke="currentColor"
                      strokeWidth="2.5"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    />
                  </svg>
                </div>
                <p className="text-sm font-semibold text-stone-900">
                  Fresh vegetables
                </p>
                <p className="mt-1 text-xs text-stone-600">
                  Seasonal produce section awaiting live backend catalogue sync.
                </p>
              </div>

              <div className="rounded-xl border border-stone-200 bg-surface-muted p-4">
                <div className="mb-3 flex h-24 items-center justify-center rounded-lg bg-white/90">
                  <svg
                    aria-hidden="true"
                    viewBox="0 0 80 64"
                    className="h-14 w-16 text-brand-700"
                    fill="none"
                  >
                    <rect
                      x="26"
                      y="16"
                      width="28"
                      height="36"
                      rx="5"
                      fill="currentColor"
                      fillOpacity="0.12"
                      stroke="currentColor"
                      strokeWidth="2.5"
                    />
                    <path
                      d="M31 16v-4h18v4M32 32h16"
                      stroke="currentColor"
                      strokeWidth="2.5"
                      strokeLinecap="round"
                    />
                  </svg>
                </div>
                <p className="text-sm font-semibold text-stone-900">
                  Dairy &amp; essentials
                </p>
                <p className="mt-1 text-xs text-stone-600">
                  Chilled staples &amp; pantry shelves backed by PostgreSQL inventory.
                </p>
              </div>
            </div>

            <p className="text-xs text-stone-600">
              Illustrative layout — actual catalogue data will come from the
              backend.
            </p>
          </div>
        </Card>
      </section>

      <section id="fulfilment-options" className="grid gap-6 md:grid-cols-2">
        <Card className="p-6">
          <Badge tone="brand">Home Delivery</Badge>
          <h2 className="mt-3 text-lg font-semibold text-stone-900">
            Local Irish delivery slots
          </h2>
          <p className="mt-2 text-sm text-stone-700">
            Customers manage validated Eircode delivery addresses and reserve
            dedicated time windows once slot booking endpoints go live in Week 3.
          </p>
        </Card>

        <Card className="p-6">
          <Badge tone="neutral">Store Collection</Badge>
          <h2 className="mt-3 text-lg font-semibold text-stone-900">
            Click &amp; Collect pickup desk
          </h2>
          <p className="mt-2 text-sm text-stone-700">
            Orders packed in-store are staged by fulfilment slot with pickup code
            handover and full EUR VAT breakdown.
          </p>
        </Card>
      </section>
    </div>
  );
}
