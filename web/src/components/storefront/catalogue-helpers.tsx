import Image from "next/image";
import { Badge } from "@/components/ui/badge";
import { getAllowedImageOrigins } from "@/lib/env";
import type { CategoryNode, CategoryTreeNode, StorefrontProduct } from "@/lib/catalogue/types";

export function formatEur(rawAmount: string): string {
  const trimmed = rawAmount.trim();
  return trimmed.startsWith("€") ? trimmed : `€${trimmed}`;
}

export function formatVatPercent(rawRate: string): string {
  const num = Number(rawRate);
  if (!Number.isFinite(num)) {
    return rawRate;
  }
  const pct = (num * 100).toFixed(2).replace(/\.?0+$/, "");
  return `${pct}%`;
}

export function hasPositiveDecimal(rawAmount: string | null | undefined): boolean {
  if (!rawAmount) {
    return false;
  }
  const num = Number(rawAmount);
  return Number.isFinite(num) && num > 0;
}

export function isHigherPrice(compareAt: string | null, unitPrice: string): boolean {
  if (!compareAt) {
    return false;
  }
  const compareNum = Number(compareAt);
  const unitNum = Number(unitPrice);
  return Number.isFinite(compareNum) && Number.isFinite(unitNum) && compareNum > unitNum;
}

export function sanitizeSafeImageUrl(
  url: string | null | undefined,
  options?: { allowedOrigins?: readonly string[] },
): string | null {
  if (!url) {
    return null;
  }
  const trimmed = url.trim();
  if (!trimmed) {
    return null;
  }
  if (trimmed.startsWith("/")) {
    if (trimmed.startsWith("//") || trimmed.startsWith("/\\")) {
      return null;
    }
    return trimmed;
  }

  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return null;
  }

  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    return null;
  }

  const allowedOrigins = options?.allowedOrigins ?? getAllowedImageOrigins();
  if (allowedOrigins.length === 0) {
    return null;
  }

  const normalizedAllowed = new Set<string>();
  for (const origin of allowedOrigins) {
    try {
      normalizedAllowed.add(new URL(origin).origin);
    } catch {
      // Ignore malformed overrides
    }
  }

  if (!normalizedAllowed.has(parsed.origin)) {
    return null;
  }

  return parsed.toString();
}

export function findCategoryBreadcrumb(
  categories: CategoryTreeNode[],
  categoryId: string,
): { department: CategoryTreeNode; category?: CategoryNode } | null {
  for (const department of categories) {
    if (department.id === categoryId) {
      return { department };
    }
    for (const child of department.children ?? []) {
      if (child.id === categoryId) {
        return { department, category: child };
      }
    }
  }
  return null;
}

export function ProductAvailabilityBadge({
  inStock,
  lowStock,
}: {
  inStock: boolean;
  lowStock: boolean;
}) {
  if (!inStock) {
    return <Badge className="border-red-200 bg-red-50 text-red-900">Out of Stock</Badge>;
  }
  if (lowStock) {
    return <Badge tone="amber">Low Stock</Badge>;
  }
  return <Badge tone="brand">In Stock</Badge>;
}

export function ProductImageFrame({
  product,
  size = "card",
}: {
  product: Pick<StorefrontProduct, "name" | "image_url">;
  size?: "card" | "detail";
}) {
  const safeSrc = sanitizeSafeImageUrl(product.image_url);

  return (
    <div
      className={
        size === "detail"
          ? "relative aspect-square w-full overflow-hidden rounded-2xl border border-stone-200 bg-brand-50/50"
          : "relative aspect-[4/3] w-full overflow-hidden rounded-xl border border-stone-200/80 bg-brand-50/50"
      }
    >
      {safeSrc ? (
        <Image
          src={safeSrc}
          alt={product.name}
          fill
          sizes={size === "detail" ? "(min-width: 768px) 45vw, 100vw" : "(min-width: 1280px) 25vw, (min-width: 640px) 50vw, 100vw"}
          className="object-cover"
        />
      ) : (
        <div className="flex h-full w-full items-center justify-center">
          <svg
            aria-hidden="true"
            viewBox="0 0 80 64"
            className={size === "detail" ? "h-24 w-28 text-brand-600/70" : "h-14 w-16 text-brand-600/70"}
            fill="none"
          >
            <rect
              x="18"
              y="18"
              width="44"
              height="34"
              rx="6"
              fill="currentColor"
              fillOpacity="0.12"
              stroke="currentColor"
              strokeWidth="2.2"
            />
            <path
              d="M28 18v-3a12 12 0 0 1 24 0v3M28 33h24"
              stroke="currentColor"
              strokeWidth="2.2"
              strokeLinecap="round"
            />
          </svg>
        </div>
      )}
    </div>
  );
}
