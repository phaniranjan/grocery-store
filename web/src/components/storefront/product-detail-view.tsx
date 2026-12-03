import Link from "next/link";
import { AddToCartControl } from "@/components/storefront/add-to-cart-control";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import {
  findCategoryBreadcrumb,
  formatEur,
  formatVatPercent,
  hasPositiveDecimal,
  isHigherPrice,
  ProductAvailabilityBadge,
  ProductImageFrame,
} from "@/components/storefront/catalogue-helpers";
import type { CategoryTreeNode, StorefrontProduct } from "@/lib/catalogue/types";

export function ProductDetailView({
  product,
  categories,
}: {
  product: StorefrontProduct;
  categories: CategoryTreeNode[];
}) {
  const breadcrumb = findCategoryBreadcrumb(categories, product.category_id);
  const showCompareAt = isHigherPrice(product.compare_at_price, product.unit_price_incl_vat);
  const showDrs = hasPositiveDecimal(product.deposit_amount_eur);

  return (
    <div className="mx-auto max-w-5xl space-y-8 px-4 py-8 sm:px-6 sm:py-10">
      <nav aria-label="Breadcrumb" className="flex flex-wrap items-center gap-2 text-xs text-stone-600">
        <Link href="/catalogue" className="font-medium hover:text-stone-900 hover:underline">
          Catalogue
        </Link>
        {breadcrumb ? (
          <>
            <span aria-hidden="true">/</span>
            <Link
              href={`/catalogue?category_id=${breadcrumb.department.id}`}
              className="font-medium hover:text-stone-900 hover:underline"
            >
              {breadcrumb.department.name}
            </Link>
            {breadcrumb.category ? (
              <>
                <span aria-hidden="true">/</span>
                <Link
                  href={`/catalogue?category_id=${breadcrumb.category.id}`}
                  className="font-medium hover:text-stone-900 hover:underline"
                >
                  {breadcrumb.category.name}
                </Link>
              </>
            ) : null}
          </>
        ) : null}
        <span aria-hidden="true">/</span>
        <span className="font-semibold text-stone-900">{product.name}</span>
      </nav>

      <div className="grid gap-8 md:grid-cols-[0.95fr_1.05fr] md:items-start">
        <ProductImageFrame product={product} size="detail" />

        <Card className="space-y-5 p-6 sm:p-8">
          <div className="space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              {product.brand ? (
                <span className="text-sm font-semibold text-brand-700">{product.brand}</span>
              ) : (
                <span className="text-sm font-semibold text-stone-600">Everyday Essential</span>
              )}
              <ProductAvailabilityBadge inStock={product.in_stock} lowStock={product.low_stock} />
            </div>

            <h1 className="text-3xl font-bold tracking-tight text-stone-900">{product.name}</h1>

            <p className="text-sm text-stone-600">
              {product.unit_display_label}
              {product.pricing_unit === "KG" ? " · Sold by weight (kg)" : " · Sold per unit"}
              {product.estimated_weight_grams
                ? ` · Approx. ${product.estimated_weight_grams}g`
                : ""}
            </p>
          </div>

          <div className="rounded-xl border border-stone-200 bg-stone-50/70 p-4">
            <div className="flex flex-wrap items-baseline gap-3">
              <span className="text-3xl font-bold text-stone-900">
                {formatEur(product.unit_price_incl_vat)}
              </span>
              {showCompareAt && product.compare_at_price ? (
                <span className="text-base text-stone-500 line-through">
                  <span className="sr-only">Was </span>
                  {formatEur(product.compare_at_price)}
                </span>
              ) : null}
              <Badge tone="neutral">
                {product.tax_category.name} ({formatVatPercent(product.tax_category.rate)} VAT)
              </Badge>
            </div>

            {showDrs ? (
              <p className="mt-2.5 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs font-medium text-amber-900">
                Irish Re-turn DRS deposit: + {formatEur(product.deposit_amount_eur)} per unit
                (0% VAT, excluded from promotional discounts).
              </p>
            ) : null}

            <p className="mt-2.5 text-xs text-stone-600">
              {product.in_stock
                ? product.low_stock
                  ? `Low stock — ${product.available_qty} available now.`
                  : `In stock (${product.available_qty} available).`
                : "Currently out of stock."}
            </p>
          </div>

          {product.description ? (
            <div>
              <h2 className="text-sm font-bold text-stone-900">Product description</h2>
              <p className="mt-1.5 text-sm leading-relaxed text-stone-700">{product.description}</p>
            </div>
          ) : null}

          {product.dietary_tags.length > 0 ? (
            <div>
              <h2 className="text-sm font-bold text-stone-900">Dietary attributes</h2>
              <div className="mt-2 flex flex-wrap gap-2">
                {product.dietary_tags.map((tag) => (
                  <Badge key={tag} tone="brand">
                    {tag}
                  </Badge>
                ))}
              </div>
            </div>
          ) : null}

          <div className="rounded-xl border border-stone-200 p-4 text-sm">
            <h2 className="font-bold text-stone-900">Allergens &amp; product details</h2>
            {product.allergens.length > 0 ? (
              <p className="mt-1.5 text-amber-900">
                Contains allergens:{" "}
                <span className="font-semibold">{product.allergens.join(", ")}</span>
              </p>
            ) : (
              <p className="mt-1.5 text-stone-600">No allergens declared on this listing.</p>
            )}
            <dl className="mt-3 grid grid-cols-2 gap-2 border-t border-stone-100 pt-3 text-xs text-stone-600">
              <div>
                <dt className="text-stone-500">SKU</dt>
                <dd className="font-mono font-medium text-stone-900">{product.sku}</dd>
              </div>
              {product.barcode ? (
                <div>
                  <dt className="text-stone-500">Barcode</dt>
                  <dd className="font-mono font-medium text-stone-900">{product.barcode}</dd>
                </div>
              ) : null}
            </dl>
          </div>

          {product.is_age_restricted ? (
            <p className="rounded-lg border border-amber-200 bg-amber-50 px-3.5 py-2.5 text-xs font-medium text-amber-900">
              Age-restricted product flag recorded on catalogue item.
            </p>
          ) : null}

          <AddToCartControl product={product} variant="detail" />

          <div className="flex flex-wrap items-center gap-3 pt-1">
            <Link
              href="/catalogue"
              className="inline-flex min-h-11 items-center justify-center rounded-lg border border-stone-300 bg-white px-5 py-2.5 text-sm font-semibold text-stone-900 hover:bg-stone-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
            >
              Back to Catalogue
            </Link>
            <span className="text-xs text-stone-500">
              Slot reservation and Stripe checkout follow in subsequent cycles.
            </span>
          </div>
        </Card>
      </div>
    </div>
  );
}
