import { Badge } from "@/components/ui/badge";
import type { BffApiErrorPayload } from "@/lib/inventory/types";

export function InventoryStatusBadge({
  inStock,
  lowStock,
}: {
  inStock: boolean;
  lowStock: boolean;
}) {
  if (!inStock) {
    return (
      <Badge className="border-red-200 bg-red-50 text-red-900">
        Out of Stock
      </Badge>
    );
  }
  if (lowStock) {
    return <Badge tone="amber">Low Stock</Badge>;
  }
  return <Badge tone="brand">In Stock</Badge>;
}

const VALID_QTY_PATTERN = /^-?\d+(?:\.\d{1,3})?$/;

export function validateClientQuantity(
  raw: string,
  options: {
    pricingUnit: "UNIT" | "KG";
    label: string;
    allowNegative?: boolean;
    mustBePositive?: boolean;
    mustBeNegative?: boolean;
  },
): string | null {
  const trimmed = raw.trim();
  if (!trimmed) {
    return `${options.label} is required.`;
  }
  if (!VALID_QTY_PATTERN.test(trimmed)) {
    return `${options.label} supports at most 3 decimal places.`;
  }
  const numeric = Number(trimmed);
  if (!Number.isFinite(numeric)) {
    return `${options.label} must be a valid number.`;
  }
  if (!options.allowNegative && numeric < 0) {
    return `${options.label} cannot be negative.`;
  }
  if (options.mustBePositive && numeric <= 0) {
    return `${options.label} must be greater than zero.`;
  }
  if (options.mustBeNegative && numeric >= 0) {
    return `${options.label} must be negative (for example -2).`;
  }
  if (options.pricingUnit === "UNIT" && trimmed.includes(".")) {
    const [, fractional] = trimmed.split(".");
    if (fractional && Number(fractional) !== 0) {
      return `${options.label} for UNIT products must be a whole number.`;
    }
  }
  return null;
}

export async function parseBffError(
  response: Response,
  fallbackMessage: string,
): Promise<{ message: string; details: string[] }> {
  try {
    const payload = (await response.json()) as Partial<BffApiErrorPayload>;
    const message = payload.error?.message || fallbackMessage;
    const rawDetails = Array.isArray(payload.error?.details) ? payload.error.details : [];
    const details = rawDetails.map((detail) => {
      const parts: string[] = [];
      if (typeof detail.row === "number") {
        parts.push(`Row ${detail.row}`);
      }
      if (typeof detail.sku === "string") {
        parts.push(`SKU ${detail.sku}`);
      }
      if (typeof detail.field === "string") {
        parts.push(`field ${detail.field}`);
      }
      if (typeof detail.reserved_qty === "string") {
        parts.push(`reserved ${detail.reserved_qty}`);
      }
      if (typeof detail.requested_on_hand_qty === "string") {
        parts.push(`requested ${detail.requested_on_hand_qty}`);
      }
      if (typeof detail.counted_qty === "string") {
        parts.push(`counted ${detail.counted_qty}`);
      }
      return parts.join(" · ");
    });
    return {
      message,
      details: details.filter(Boolean),
    };
  } catch {
    return { message: fallbackMessage, details: [] };
  }
}
