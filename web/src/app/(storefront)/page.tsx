import Link from "next/link";
import { CategoryImageFrame } from "@/components/storefront/category-image-frame";
import { HeroImageFrame } from "@/components/storefront/hero-image-frame";
import { ProductCard } from "@/components/storefront/product-card";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { fetchCategoryTree, fetchPublicProducts } from "@/lib/catalogue/api";
import type { CategoryTreeNode, StorefrontProduct } from "@/lib/catalogue/types";

export const dynamic = "force-dynamic";

const FRESH_PRODUCE_SLUGS = ["fresh-produce", "fresh-vegetables", "produce", "vegetables"];
const DAIRY_EGGS_SLUGS = ["dairy-eggs", "dairy-essentials", "dairy"];
const DRINKS_RETURN_SLUGS = ["drinks-return", "drinks", "beverages"];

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

  const freshVegetablesHref = resolveCategoryDepartmentHref(categories, FRESH_PRODUCE_SLUGS);
  const dairyEssentialsHref = resolveCategoryDepartmentHref(categories, DAIRY_EGGS_SLUGS);
  const drinksReturnHref = resolveCategoryDepartmentHref(categories, DRINKS_RETURN_SLUGS);

  const extraDepartments = categories.filter((dept) => {
    const slug = dept.slug.trim().toLowerCase();
    return (
      dept.is_active &&
      !FRESH_PRODUCE_SLUGS.includes(slug) &&
      !DAIRY_EGGS_SLUGS.includes(slug)
    );
  });

  return (
    <div className="mx-auto max-w-7xl space-y-12 px-4 py-6 sm:space-y-14 sm:px-6 sm:py-10 lg:px-8">
      <section
        aria-labelledby="hero-heading"
        className="relative flex min-h-[380px] items-center overflow-hidden rounded-3xl bg-brand-900 text-white shadow-md sm:min-h-[450px] lg:min-h-[510px]"
      >
        <HeroImageFrame
          src="/images/hero/storefront-hero.webp"
          alt="Abundant fresh produce, artisan sourdough loaf, and orchard fruit on a wooden kitchen table"
        />

        <div
          aria-hidden="true"
          className="absolute inset-0 bg-gradient-to-r from-brand-900/95 via-brand-900/75 to-brand-900/25 sm:via-brand-900/60 sm:to-transparent"
        />

        <div className="relative z-10 max-w-xl px-6 py-12 sm:px-10 sm:py-16 lg:px-14">
          <span className="inline-flex items-center rounded-full border border-white/25 bg-white/15 px-3 py-1 text-xs font-semibold tracking-wide text-white backdrop-blur-sm">
            Online Grocery · Ireland
          </span>

          <h1
            id="hero-heading"
            className="mt-4 text-3xl font-bold tracking-tight text-white sm:text-5xl sm:leading-[1.08]"
          >
            Fresh groceries, delivered to your door.
          </h1>

          <p className="mt-4 max-w-lg text-base leading-relaxed text-brand-50/95 sm:text-lg">
            Everyday Irish produce, dairy staples, and pantry essentials packed with
            live store stock for home delivery or pickup.
          </p>

          <div className="mt-7 flex flex-wrap items-center gap-3">
            <Link
              href="/catalogue"
              className="inline-flex min-h-11 items-center justify-center rounded-xl bg-white px-6 py-3 text-sm font-bold text-brand-900 shadow-sm transition-colors hover:bg-brand-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-white focus-visible:ring-offset-2 focus-visible:ring-offset-brand-900"
            >
              Shop Now
            </Link>
            <a
              href="#fulfilment-options"
              className="inline-flex min-h-11 items-center justify-center rounded-xl border border-white/35 bg-brand-900/40 px-5 py-3 text-sm font-semibold text-white backdrop-blur-sm transition-colors hover:bg-white/15 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-white focus-visible:ring-offset-2 focus-visible:ring-offset-brand-900"
            >
              Explore fulfilment options
            </a>
          </div>
        </div>
      </section>

      <section aria-labelledby="daily-aisles-heading" className="space-y-5">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div className="space-y-1.5">
            <div className="flex flex-wrap items-center gap-2.5">
              <h2
                id="daily-aisles-heading"
                className="text-2xl font-bold tracking-tight text-stone-900 sm:text-3xl"
              >
                Daily Aisles
              </h2>
              <Badge tone="brand">Live Catalogue</Badge>
            </div>
            <p className="text-sm text-stone-600">
              Browse core departments linked directly to live store stock, EUR VAT, and Re-turn DRS deposits.
            </p>
          </div>
          <Link
            href="/catalogue"
            className="inline-flex min-h-10 items-center justify-center rounded-lg border border-stone-300 bg-white px-4 py-2 text-sm font-semibold text-stone-900 hover:bg-stone-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2"
          >
            All departments
          </Link>
        </div>

        <div className="grid gap-5 md:grid-cols-2">
          <Link
            href={freshVegetablesHref}
            className="group grid gap-4 rounded-2xl border border-stone-200/90 bg-brand-50/70 p-4 shadow-sm transition-colors hover:border-brand-600/40 hover:bg-brand-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2 sm:grid-cols-[1.05fr_1fr] sm:items-center"
          >
            <CategoryImageFrame
              src="/images/categories/fresh-vegetables.webp"
              alt="Selection of fresh seasonal vegetables and produce"
            />
            <div className="flex h-full flex-col justify-between space-y-3 py-1">
              <div>
                <p className="text-xs font-semibold uppercase tracking-wide text-brand-700">
                  Produce Department
                </p>
                <p className="mt-1 text-lg font-bold text-stone-900 group-hover:text-brand-800">
                  Fresh vegetables
                </p>
                <p className="mt-1.5 text-sm text-stone-600">
                  Seasonal produce with transparent EUR unit and weight pricing.
                </p>
              </div>
              <span className="text-sm font-semibold text-brand-700 group-hover:underline">
                Shop produce →
              </span>
            </div>
          </Link>

          <Link
            href={dairyEssentialsHref}
            className="group grid gap-4 rounded-2xl border border-stone-200/90 bg-white p-4 shadow-sm transition-colors hover:border-brand-600/40 hover:bg-brand-50/30 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2 sm:grid-cols-[1.05fr_1fr] sm:items-center"
          >
            <CategoryImageFrame
              src="/images/categories/dairy-essentials.webp"
              alt="Irish milk, free-range eggs, cheese, and dairy essentials"
            />
            <div className="flex h-full flex-col justify-between space-y-3 py-1">
              <div>
                <p className="text-xs font-semibold uppercase tracking-wide text-brand-700">
                  Chilled &amp; Pantry
                </p>
                <p className="mt-1 text-lg font-bold text-stone-900 group-hover:text-brand-800">
                  Dairy &amp; essentials
                </p>
                <p className="mt-1.5 text-sm text-stone-600">
                  Chilled staples &amp; pantry shelves backed by live catalogue stock.
                </p>
              </div>
              <span className="text-sm font-semibold text-brand-700 group-hover:underline">
                Shop dairy &amp; eggs →
              </span>
            </div>
          </Link>
        </div>

        {extraDepartments.length > 0 ? (
          <div className="flex flex-wrap items-center gap-2 pt-1">
            <span className="text-xs font-semibold uppercase tracking-wide text-stone-500">
              More aisles:
            </span>
            {extraDepartments.map((dept) => (
              <Link
                key={dept.id}
                href={`/catalogue?category_id=${encodeURIComponent(dept.id)}`}
                className="inline-flex min-h-9 items-center rounded-full border border-stone-300 bg-white px-3.5 py-1.5 text-xs font-semibold text-stone-800 transition-colors hover:border-brand-600/40 hover:bg-brand-50 hover:text-brand-800 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              >
                {dept.name}
              </Link>
            ))}
          </div>
        ) : null}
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

      <section
        aria-labelledby="seasonal-editorial-heading"
        className="grid gap-6 lg:grid-cols-[1.2fr_0.8fr]"
      >
        <Card className="grid overflow-hidden border-stone-200/90 bg-white sm:grid-cols-2">
          <div className="p-4 sm:p-5">
            <CategoryImageFrame
              src="/images/editorial/seasonal-harvest.webp"
              alt="Seasonal market harvest produce crate with orchard apples, kale, carrots, and potatoes"
            />
          </div>
          <div className="flex flex-col justify-between p-5 sm:p-6">
            <div>
              <Badge tone="brand">Seasonal Selection</Badge>
              <h2
                id="seasonal-editorial-heading"
                className="mt-3 text-xl font-bold tracking-tight text-stone-900"
              >
                Market-fresh seasonal harvest
              </h2>
              <p className="mt-2 text-sm leading-relaxed text-stone-600">
                Orchard apples, root vegetables, and leafy greens curated for everyday
                Irish kitchens with live catalogue pricing and stock accuracy.
              </p>
            </div>
            <div className="pt-4">
              <Link
                href={freshVegetablesHref}
                className="inline-flex min-h-10 items-center justify-center rounded-lg bg-brand-600 px-4 py-2 text-sm font-semibold text-white hover:bg-brand-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2"
              >
                Explore seasonal produce
              </Link>
            </div>
          </div>
        </Card>

        <Card className="flex flex-col justify-between border-brand-600/20 bg-brand-50/70 p-6">
          <div>
            <Badge tone="brand">Irish EUR Pricing</Badge>
            <h2 className="mt-3 text-xl font-bold tracking-tight text-stone-900">
              Transparent VAT &amp; Re-turn deposits
            </h2>
            <p className="mt-2 text-sm leading-relaxed text-stone-700">
              Every item displays EUR pricing inclusive of its applicable Irish VAT rate,
              alongside itemised 0% VAT Re-turn Deposit Return Scheme charges wherever eligible
              containers apply.
            </p>
          </div>
          <div className="pt-5">
            <Link
              href={drinksReturnHref}
              className="inline-flex min-h-10 items-center justify-center rounded-lg border border-brand-600/30 bg-white px-4 py-2 text-sm font-semibold text-brand-800 hover:bg-brand-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2"
            >
              View eligible drinks &amp; catalogue
            </Link>
          </div>
        </Card>
      </section>

      <section id="fulfilment-options" aria-labelledby="fulfilment-heading" className="space-y-5">
        <div>
          <Badge tone="neutral">How Fulfilment Works</Badge>
          <h2
            id="fulfilment-heading"
            className="mt-2 text-2xl font-bold tracking-tight text-stone-900 sm:text-3xl"
          >
            Delivery slots or Click &amp; Collect
          </h2>
        </div>

        <div className="grid gap-6 md:grid-cols-2">
          <Card className="flex flex-col justify-between p-6">
            <div>
              <div className="flex items-center justify-between gap-2">
                <Badge tone="brand">Home Delivery</Badge>
                <span className="text-xs font-medium text-stone-500">Eircode-checked</span>
              </div>
              <h3 className="mt-3 text-lg font-semibold text-stone-900">
                Local Irish delivery slots
              </h3>
              <p className="mt-2 text-sm leading-relaxed text-stone-700">
                Save Eircode-validated Irish delivery addresses and book dedicated
                two-hour fulfilment windows at checkout.
              </p>
            </div>
            <div className="mt-5 flex flex-wrap gap-3 border-t border-stone-100 pt-4 text-xs font-semibold">
              <Link
                href="/catalogue"
                className="text-brand-700 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              >
                Start shopping →
              </Link>
              <Link
                href="/account"
                className="text-stone-700 hover:text-stone-900 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              >
                Manage saved addresses
              </Link>
            </div>
          </Card>

          <Card className="flex flex-col justify-between p-6">
            <div>
              <div className="flex items-center justify-between gap-2">
                <Badge tone="neutral">Store Collection</Badge>
                <span className="text-xs font-medium text-stone-500">Pickup code handover</span>
              </div>
              <h3 className="mt-3 text-lg font-semibold text-stone-900">
                Click &amp; Collect pickup desk
              </h3>
              <p className="mt-2 text-sm leading-relaxed text-stone-700">
                Orders packed in-store are staged by fulfilment slot with pickup code
                handover and full EUR VAT breakdown.
              </p>
            </div>
            <div className="mt-5 flex flex-wrap gap-3 border-t border-stone-100 pt-4 text-xs font-semibold">
              <Link
                href="/catalogue"
                className="text-brand-700 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              >
                Choose items →
              </Link>
              <Link
                href="/orders"
                className="text-stone-700 hover:text-stone-900 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              >
                Track orders
              </Link>
            </div>
          </Card>
        </div>
      </section>
    </div>
  );
}
