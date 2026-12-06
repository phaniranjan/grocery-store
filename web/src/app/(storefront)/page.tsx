import Link from "next/link";
import { CategoryImageFrame } from "@/components/storefront/category-image-frame";
import { ProductCard } from "@/components/storefront/product-card";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { fetchCategoryTree, fetchPublicProducts } from "@/lib/catalogue/api";
import type { CategoryTreeNode, StorefrontProduct } from "@/lib/catalogue/types";

export const dynamic = "force-dynamic";

function findCategoryBySlug(
  nodes: CategoryTreeNode[],
  candidateSlugs: readonly string[],
): CategoryTreeNode | null {
  for (const node of nodes) {
    const slug = node.slug.trim().toLowerCase();
    if (candidateSlugs.includes(slug)) {
      return node;
    }
    if (node.children && node.children.length > 0) {
      const childMatch = findCategoryBySlug(node.children, candidateSlugs);
      if (childMatch) {
        return childMatch;
      }
    }
  }
  return null;
}

function resolveCategoryDepartmentHref(
  categories: CategoryTreeNode[],
  candidateSlugs: readonly string[],
): string {
  const match = findCategoryBySlug(categories, candidateSlugs);
  if (!match) {
    return "/catalogue";
  }
  return `/catalogue?category_id=${encodeURIComponent(match.id)}`;
}

export default async function StorefrontHomePage() {
  const [categoriesResult, productsResult] = await Promise.allSettled([
    fetchCategoryTree(),
    fetchPublicProducts({ limit: 4, sort: "relevance" }),
  ]);

  const categories: CategoryTreeNode[] =
    categoriesResult.status === "fulfilled" ? categoriesResult.value : [];
  const featuredProducts: StorefrontProduct[] =
    productsResult.status === "fulfilled" ? productsResult.value.items : [];
  const featuredUnavailable = productsResult.status === "rejected";

  const freshVegetablesHref = resolveCategoryDepartmentHref(categories, [
    "fresh-produce",
    "fresh-vegetables",
    "produce",
    "vegetables",
  ]);
  const dairyEssentialsHref = resolveCategoryDepartmentHref(categories, [
    "dairy-eggs",
    "dairy-essentials",
    "dairy",
  ]);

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
              <Link
                href={freshVegetablesHref}
                className="group flex flex-col justify-between rounded-xl border border-stone-200 bg-brand-50/70 p-3.5 transition-colors hover:border-brand-600/40 hover:bg-brand-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2"
              >
                <div className="space-y-3">
                  <CategoryImageFrame
                    src="/images/categories/fresh-vegetables.webp"
                    alt="Selection of fresh seasonal vegetables and produce"
                    priority
                  />
                  <div>
                    <p className="text-sm font-semibold text-stone-900 group-hover:text-brand-800">
                      Fresh vegetables
                    </p>
                    <p className="mt-1 text-xs text-stone-600">
                      Seasonal produce with transparent EUR unit and weight pricing.
                    </p>
                  </div>
                </div>
                <span className="mt-2.5 text-xs font-semibold text-brand-700 group-hover:underline">
                  Shop produce →
                </span>
              </Link>

              <Link
                href={dairyEssentialsHref}
                className="group flex flex-col justify-between rounded-xl border border-stone-200 bg-surface-muted p-3.5 transition-colors hover:border-brand-600/40 hover:bg-brand-50/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2"
              >
                <div className="space-y-3">
                  <CategoryImageFrame
                    src="/images/categories/dairy-essentials.webp"
                    alt="Irish milk, free-range eggs, cheese, and dairy essentials"
                    priority
                  />
                  <div>
                    <p className="text-sm font-semibold text-stone-900 group-hover:text-brand-800">
                      Dairy &amp; essentials
                    </p>
                    <p className="mt-1 text-xs text-stone-600">
                      Chilled staples &amp; pantry shelves backed by live catalogue stock.
                    </p>
                  </div>
                </div>
                <span className="mt-2.5 text-xs font-semibold text-brand-700 group-hover:underline">
                  Shop dairy &amp; eggs →
                </span>
              </Link>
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
