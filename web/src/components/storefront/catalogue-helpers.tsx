import { Badge } from "@/components/ui/badge";
import { getAllowedImageOrigins } from "@/lib/env";
import type { CategoryNode, CategoryTreeNode } from "@/lib/catalogue/types";

export { ProductImageFrame, type ProductImageSize } from "@/components/storefront/product-image-frame";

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
