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
const MAX_INVENTORY_QTY = 9999999.999;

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
  if (Math.abs(numeric) > MAX_INVENTORY_QTY) {
    return `${options.label} must not exceed 9,999,999.999.`;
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
      if (typeof detail.first_row === "number") {
        parts.push(`conflicts with Row ${detail.first_row}`);
      }
      if (typeof detail.sku === "string") {
        parts.push(`SKU ${detail.sku}`);
      } else if (typeof detail.product_id === "string") {
        parts.push(`product ${detail.product_id}`);
      }
      if (typeof detail.field === "string") {
        parts.push(`field ${detail.field}`);
      }
      if (typeof detail.reason === "string") {
        parts.push(`reason ${detail.reason}`);
      }
      if (typeof detail.current_on_hand_qty === "string") {
        parts.push(`current ${detail.current_on_hand_qty}`);
      }
      if (typeof detail.counted_qty === "string") {
        parts.push(`counted ${detail.counted_qty}`);
      }
      if (typeof detail.delta_qty === "string") {
        parts.push(`delta ${detail.delta_qty}`);
      }
      if (typeof detail.reserved_qty === "string") {
        parts.push(`reserved ${detail.reserved_qty}`);
      }
      if (typeof detail.requested_on_hand_qty === "string") {
        parts.push(`requested ${detail.requested_on_hand_qty}`);
      }
      if (
        typeof detail.expected_version === "number" &&
        typeof detail.current_version === "number"
      ) {
        parts.push(`version ${detail.expected_version} vs ${detail.current_version}`);
      }
      if (typeof detail.total === "number" && typeof detail.max_rows === "number") {
        parts.push(`matching SKUs ${detail.total} (limit ${detail.max_rows})`);
      }
      if (parts.length === 0 && typeof detail.msg === "string") {
        const loc = Array.isArray(detail.loc)
          ? detail.loc.filter((seg) => seg !== "body").join(".")
          : "";
        parts.push(loc ? `${loc}: ${detail.msg}` : detail.msg);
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

export async function downloadInventoryCsvExport(
  exportHref: string,
): Promise<
  | { ok: true }
  | { ok: false; sessionExpired: boolean; message: string; details: string[] }
> {
  try {
    const response = await fetch(exportHref, {
      method: "GET",
      credentials: "same-origin",
    });

    if (response.status === 401) {
      return {
        ok: false,
        sessionExpired: true,
        message: "Session expired.",
        details: [],
      };
    }

    if (!response.ok) {
      const parsed = await parseBffError(
        response,
        "Unable to export stock-take CSV. Please narrow your filters and try again.",
      );
      return {
        ok: false,
        sessionExpired: false,
        message: parsed.message,
        details: parsed.details,
      };
    }

    const csvText = await response.text();
    const blob = new Blob([csvText], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "inventory-stock-take.csv";
    link.click();
    URL.revokeObjectURL(url);
    return { ok: true };
  } catch {
    return {
      ok: false,
      sessionExpired: false,
      message: "Network error while exporting stock-take CSV. Please try again.",
      details: [],
    };
  }
}
