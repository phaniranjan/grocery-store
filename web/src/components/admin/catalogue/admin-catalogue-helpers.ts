export { parseBffError } from "@/components/admin/inventory/inventory-helpers";
export { formatEur, formatVatPercent } from "@/components/storefront/catalogue-helpers";
import type { CategoryResponse, CategoryTreeNode } from "@/lib/admin-catalogue/types";

export interface FlatCategoryOption {
  category: CategoryResponse;
  isChild: boolean;
  displayLabel: string;
  parentName: string | null;
}

export function flattenCategoryOptions(tree: CategoryTreeNode[]): FlatCategoryOption[] {
  const flat: FlatCategoryOption[] = [];
  for (const root of tree) {
    flat.push({
      category: root,
      isChild: false,
      displayLabel: root.name,
      parentName: null,
    });
    for (const child of root.children ?? []) {
      flat.push({
        category: child,
        isChild: true,
        displayLabel: `${root.name} › ${child.name}`,
        parentName: root.name,
      });
    }
  }
  return flat;
}

export function isNonNegativeDecimalString(raw: string, maxDecimals = 2): boolean {
  const trimmed = raw.trim();
  if (!trimmed) {
    return false;
  }
  const re = new RegExp(`^\\d+(?:\\.\\d{1,${maxDecimals}})?$`);
  return re.test(trimmed);
}

export function parseCsvTags(raw: string): string[] {
  return raw
    .split(",")
    .map((part) => part.trim())
    .filter(Boolean);
}
