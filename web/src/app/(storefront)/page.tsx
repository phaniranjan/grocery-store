import Link from "next/link";
import { ProductCard } from "@/components/storefront/product-card";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { fetchPublicProducts } from "@/lib/catalogue/api";
import type { StorefrontProduct } from "@/lib/catalogue/types";

export const dynamic = "force-dynamic";

export default async function StorefrontHomePage() {
  let featuredProducts: StorefrontProduct[] = [];
  let featuredUnavailable = false;
  try {
    const response = await fetchPublicProducts({ limit: 4, sort: "relevance" });
    featuredProducts = response.items;
  } catch {
    featuredUnavailable = true;
  }

  return (
    <div className="mx-auto max-w-7xl space-y-12 px-4 py-10 sm:px-6 sm:py-14 lg:px-8">
      <section className="grid gap-8 lg:grid-cols-[1.15fr_0.85fr] lg:items-center">
        <div className="space-y-6">
          <Badge tone="brand">Online Grocery · Ireland</Badge>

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
                Daily Aisles
              </span>
              <Badge tone="brand">Live Catalogue</Badge>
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
                  Seasonal produce with transparent EUR unit and weight pricing.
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
              Browse live stock, EUR VAT and Re-turn DRS deposits in the catalogue.
            </p>
          </div>
        </Card>
      </section>

      <section aria-labelledby="featured-groceries-heading" className="space-y-5">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <Badge tone="brand">In Store Today</Badge>
            <h2
              id="featured-groceries-heading"
              className="mt-2 text-2xl font-bold tracking-tight text-stone-900 sm:text-3xl"
            >
              Featured groceries
            </h2>
            <p className="mt-1 text-sm text-stone-700">
              Hand-picked staples with live store stock, EUR VAT, and Irish Re-turn deposit breakdown.
            </p>
          </div>
          <Link
            href="/catalogue"
            className="inline-flex min-h-10 items-center justify-center rounded-lg border border-stone-300 bg-white px-4 py-2 text-sm font-semibold text-stone-900 hover:bg-stone-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2"
          >
            View all groceries
          </Link>
        </div>

        {featuredProducts.length > 0 ? (
          <div className="grid grid-cols-1 gap-5 sm:grid-cols-2 lg:grid-cols-4">
            {featuredProducts.map((product) => (
              <ProductCard key={product.id} product={product} />
            ))}
          </div>
        ) : (
          <Card className="flex flex-wrap items-center justify-between gap-4 border-stone-200 bg-white p-6">
            <div className="space-y-1">
              <p className="text-sm font-semibold text-stone-900">
                {featuredUnavailable
                  ? "Live product highlights are temporarily offline."
                  : "Browse the live grocery aisles in our full catalogue."}
              </p>
              <p className="text-sm text-stone-600">
                Visit the catalogue for real-time EUR pricing, dietary filters, and stock availability.
              </p>
            </div>
            <Link
              href="/catalogue"
              className="inline-flex min-h-10 items-center justify-center rounded-lg bg-brand-600 px-4 py-2 text-sm font-semibold text-white hover:bg-brand-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2"
            >
              Browse full catalogue
            </Link>
          </Card>
        )}
      </section>

      <section id="fulfilment-options" className="grid gap-6 md:grid-cols-2">
        <Card className="p-6">
          <Badge tone="brand">Home Delivery</Badge>
          <h2 className="mt-3 text-lg font-semibold text-stone-900">
            Local Irish delivery slots
          </h2>
          <p className="mt-2 text-sm text-stone-700">
            Save Eircode-validated Irish delivery addresses and book dedicated
            two-hour fulfilment windows at checkout.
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
