import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { ProductDetailView } from "@/components/storefront/product-detail-view";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { ApiClientError } from "@/lib/api/errors";
import { fetchCategoryTree, fetchPublicProduct, isValidUuid } from "@/lib/catalogue/api";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Product Details",
};

export default async function ProductDetailPage({
  params,
}: {
  params: Promise<{ productId: string }>;
}) {
  const { productId } = await params;

  if (!isValidUuid(productId)) {
    notFound();
  }

  const [productResult, categoriesResult] = await Promise.allSettled([
    fetchPublicProduct(productId),
    fetchCategoryTree(),
  ]);

  if (productResult.status === "rejected") {
    const reason = productResult.reason;
    if (reason instanceof ApiClientError && reason.status === 404) {
      notFound();
    }

    return (
      <div className="mx-auto max-w-2xl px-4 py-12 sm:px-6">
        <Card className="p-6 sm:p-8">
          <Badge tone="amber">Service Unavailable</Badge>
          <h1 className="mt-3 text-2xl font-bold tracking-tight text-stone-900">
            Unable to load product details
          </h1>
          <p className="mt-2 text-sm text-stone-700">
            The product catalogue could not be reached right now. Please try again shortly.
          </p>
          <div className="mt-6">
            <Link
              href="/catalogue"
              className="inline-flex min-h-11 items-center justify-center rounded-lg bg-brand-600 px-5 py-2.5 text-sm font-semibold text-white shadow-sm hover:bg-brand-700"
            >
              Return to Catalogue
            </Link>
          </div>
        </Card>
      </div>
    );
  }

  const categories = categoriesResult.status === "fulfilled" ? categoriesResult.value : [];
  return <ProductDetailView product={productResult.value} categories={categories} />;
}
