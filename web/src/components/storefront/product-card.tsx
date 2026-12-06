import Link from "next/link";
import { AddToCartControl } from "@/components/storefront/add-to-cart-control";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import {
  formatEur,
  formatVatPercent,
  hasPositiveDecimal,
  isHigherPrice,
  ProductAvailabilityBadge,
  ProductImageFrame,
} from "@/components/storefront/catalogue-helpers";
import type { StorefrontProduct } from "@/lib/catalogue/types";

export function ProductCard({
  product,
  categoryName,
}: {
  product: StorefrontProduct;
  categoryName?: string | undefined;
}) {
  const showCompareAt = isHigherPrice(product.compare_at_price, product.unit_price_incl_vat);
  const showDrs = hasPositiveDecimal(product.deposit_amount_eur);

  return (
    <Card className="flex h-full flex-col justify-between overflow-hidden p-4 transition-shadow hover:shadow-md sm:p-5">
      <div>
        <Link
          href={`/products/${product.id}`}
          aria-hidden="true"
          tabIndex={-1}
          className="block rounded-xl focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
        >
          <ProductImageFrame product={product} size="card" />
        </Link>

        <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
          <span className="text-xs font-medium text-stone-600">
            {categoryName || product.brand || "Grocery"}
          </span>
          <ProductAvailabilityBadge inStock={product.in_stock} lowStock={product.low_stock} />
        </div>

        <h3 className="mt-1.5 line-clamp-2 min-h-[2.75rem] text-base font-bold leading-snug text-stone-900">
          <Link
            href={`/products/${product.id}`}
            className="rounded hover:text-brand-700 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
          >
            {product.name}
          </Link>
        </h3>

        <p className="mt-0.5 text-xs text-stone-600">
          {product.brand ? `${product.brand} · ` : ""}
          {product.unit_display_label}
          {product.pricing_unit === "KG" ? " (per kg)" : ""}
        </p>

        <div className="mt-2.5 min-h-[1.625rem]">
          {product.dietary_tags.length > 0 ? (
            <div className="flex flex-wrap gap-1.5">
              {product.dietary_tags.slice(0, 3).map((tag) => (
                <Badge key={tag} tone="neutral">
                  {tag}
                </Badge>
              ))}
            </div>
          ) : null}
        </div>
      </div>

      <div className="mt-4 flex flex-col gap-2.5 border-t border-stone-100 pt-3">
        <div className="flex flex-wrap items-baseline gap-2">
          <span className="text-lg font-bold text-stone-900">
            {formatEur(product.unit_price_incl_vat)}
          </span>
          {showCompareAt && product.compare_at_price ? (
            <span className="text-xs text-stone-500 line-through">
              <span className="sr-only">Was </span>
              {formatEur(product.compare_at_price)}
            </span>
          ) : null}
          <span className="ml-auto text-xs text-stone-600">
            VAT {formatVatPercent(product.tax_category.rate)}
          </span>
        </div>

        <div className="min-h-[1rem]">
          {showDrs ? (
            <p className="text-xs font-medium text-amber-900">
              + {formatEur(product.deposit_amount_eur)} DRS deposit (0% VAT)
            </p>
          ) : null}
        </div>

        <div className="space-y-2 pt-0.5">
          <AddToCartControl product={product} variant="card" />
          <Link
            href={`/products/${product.id}`}
            className="inline-flex min-h-9 w-full items-center justify-center rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-xs font-semibold text-stone-900 hover:bg-stone-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
          >
            View details
          </Link>
        </div>
      </div>
    </Card>
  );
}
