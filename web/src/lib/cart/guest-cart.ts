import type {
  CartItemResponse,
  CartItemWarningResponse,
  CartResponse,
  GuestCartEntry,
  SubstitutionPreference,
} from "@/lib/cart/types";
import type { PricingUnit, StorefrontProduct } from "@/lib/catalogue/types";

export const GUEST_CART_STORAGE_KEY = "grocery_guest_cart_v1";
const MAX_MILLI_QTY = BigInt("9999999999");

export function parseMilliQty(raw: string): bigint | null {
  const trimmed = raw.trim();
  if (!/^\d+(?:\.\d{1,3})?$/.test(trimmed)) {
    return null;
  }
  const [wholePart = "0", fracPart = ""] = trimmed.split(".");
  const normalizedFrac = fracPart.padEnd(3, "0");
  const milli = BigInt(wholePart) * 1000n + BigInt(normalizedFrac);
  if (milli <= 0n || milli > MAX_MILLI_QTY) {
    return null;
  }
  return milli;
}

export function formatMilliQty(milli: bigint): string {
  const safe = milli < 0n ? 0n : milli;
  const whole = safe / 1000n;
  const frac = (safe % 1000n).toString().padStart(3, "0");
  return `${whole.toString()}.${frac}`;
}

export function parseEurCents(raw: string): bigint | null {
  const trimmed = raw.trim();
  if (!/^-?\d+(?:\.\d{1,2})?$/.test(trimmed)) {
    return null;
  }
  const negative = trimmed.startsWith("-");
  const unsigned = negative ? trimmed.slice(1) : trimmed;
  const [whole = "0", frac = ""] = unsigned.split(".");
  const cents = BigInt(whole) * 100n + BigInt(frac.padEnd(2, "0"));
  return negative ? -cents : cents;
}

export function formatEurCents(cents: bigint): string {
  const negative = cents < 0n;
  const abs = negative ? -cents : cents;
  const whole = abs / 100n;
  const frac = (abs % 100n).toString().padStart(2, "0");
  return `${negative ? "-" : ""}${whole.toString()}.${frac}`;
}

export function multiplyEurByMilliQty(unitEur: string, milliQty: bigint): string {
  const unitCents = parseEurCents(unitEur) ?? 0n;
  const product = unitCents * milliQty;
  const roundedCents = (product + 500n) / 1000n;
  return formatEurCents(roundedCents);
}

export function validateCartQuantityInput(
  rawQty: string,
  pricingUnit: PricingUnit,
): { ok: true; normalized: string; milli: bigint } | { ok: false; message: string } {
  const milli = parseMilliQty(rawQty);
  if (milli === null) {
    return {
      ok: false,
      message: "Enter a positive quantity up to 3 decimal places.",
    };
  }
  if (pricingUnit === "UNIT" && milli % 1000n !== 0n) {
    return {
      ok: false,
      message: "This item is sold per unit and requires a whole number quantity.",
    };
  }
  return {
    ok: true,
    normalized: formatMilliQty(milli),
    milli,
  };
}

export function readGuestCartEntries(): GuestCartEntry[] {
  if (typeof window === "undefined") {
    return [];
  }
  try {
    const raw = window.localStorage.getItem(GUEST_CART_STORAGE_KEY);
    if (!raw) {
      return [];
    }
    const parsed = JSON.parse(raw) as unknown;
    if (!Array.isArray(parsed)) {
      return [];
    }
    const entries: GuestCartEntry[] = [];
    for (const item of parsed) {
      if (typeof item !== "object" || item === null) {
        continue;
      }
      const rec = item as Record<string, unknown>;
      if (
        typeof rec.product_id === "string" &&
        typeof rec.quantity === "string" &&
        parseMilliQty(rec.quantity) !== null
      ) {
        const pref: SubstitutionPreference | null =
          rec.substitution_pref === "REFUND" || rec.substitution_pref === "ALLOW_SIMILAR"
            ? rec.substitution_pref
            : null;
        entries.push({
          product_id: rec.product_id,
          quantity: formatMilliQty(parseMilliQty(rec.quantity)!),
          substitution_pref: pref,
          unit_price_snapshot_eur:
            typeof rec.unit_price_snapshot_eur === "string" ? rec.unit_price_snapshot_eur : "0.00",
          deposit_snapshot_eur:
            typeof rec.deposit_snapshot_eur === "string" ? rec.deposit_snapshot_eur : "0.00",
          tax_rate_snapshot:
            typeof rec.tax_rate_snapshot === "string" ? rec.tax_rate_snapshot : "0.0000",
        });
      }
    }
    return entries;
  } catch {
    return [];
  }
}

export function writeGuestCartEntries(entries: GuestCartEntry[]): void {
  if (typeof window === "undefined") {
    return;
  }
  try {
    if (entries.length === 0) {
      window.localStorage.removeItem(GUEST_CART_STORAGE_KEY);
    } else {
      window.localStorage.setItem(GUEST_CART_STORAGE_KEY, JSON.stringify(entries));
    }
  } catch {
    // Ignore storage quota errors gracefully
  }
}

export function clearGuestCartEntries(): void {
  writeGuestCartEntries([]);
}

export function hydrateGuestCartFromProducts(
  entries: GuestCartEntry[],
  productsById: ReadonlyMap<string, StorefrontProduct>,
): CartResponse {
  const hydratedItems: CartItemResponse[] = [];
  let subtotalCents = 0n;
  let depositCents = 0n;
  let hasWarnings = false;
  let hasPriceChanges = false;
  let hasStockIssues = false;

  for (const entry of entries) {
    const product = productsById.get(entry.product_id);
    if (!product) {
      continue;
    }

    const qtyMilli = parseMilliQty(entry.quantity) ?? 1000n;
    const availableMilli = parseMilliQty(product.available_qty) ?? 0n;
    const inStock = availableMilli > 0n && product.in_stock;
    const insufficientStock = availableMilli < qtyMilli;
    const livePriceCents = parseEurCents(product.unit_price_incl_vat) ?? 0n;
    const snapPriceCents = parseEurCents(entry.unit_price_snapshot_eur) ?? livePriceCents;
    const liveDepositCents = parseEurCents(product.deposit_amount_eur) ?? 0n;
    const snapDepositCents = parseEurCents(entry.deposit_snapshot_eur) ?? liveDepositCents;

    const priceChanged = livePriceCents !== snapPriceCents;
    const depositChanged = liveDepositCents !== snapDepositCents;
    const taxRateChanged = product.tax_category.rate !== entry.tax_rate_snapshot;

    const warnings: CartItemWarningResponse[] = [];
    if (!product.is_active) {
      warnings.push({
        code: "PRODUCT_INACTIVE",
        message: `${product.name} is no longer available for purchase.`,
      });
    }
    if (!inStock) {
      warnings.push({
        code: "OUT_OF_STOCK",
        message: `${product.name} is currently out of stock.`,
      });
    } else if (insufficientStock) {
      warnings.push({
        code: "INSUFFICIENT_STOCK",
        message: `Only ${product.available_qty} of ${product.name} remain in stock (cart requests ${entry.quantity}).`,
      });
    }
    if (priceChanged) {
      warnings.push({
        code: "PRICE_CHANGED",
        message: `Unit price changed from EUR ${entry.unit_price_snapshot_eur} to EUR ${product.unit_price_incl_vat} since addition.`,
      });
    }
    if (depositChanged) {
      warnings.push({
        code: "DEPOSIT_CHANGED",
        message: `DRS deposit changed from EUR ${entry.deposit_snapshot_eur} to EUR ${product.deposit_amount_eur} since addition.`,
      });
    }
    if (taxRateChanged) {
      warnings.push({
        code: "TAX_RATE_CHANGED",
        message: "Applicable VAT rate changed since addition.",
      });
    }

    if (warnings.length > 0) {
      hasWarnings = true;
    }
    if (priceChanged || depositChanged || taxRateChanged) {
      hasPriceChanges = true;
    }
    if (!product.is_active || !inStock || insufficientStock) {
      hasStockIssues = true;
    }

    const lineSubtotalStr = multiplyEurByMilliQty(product.unit_price_incl_vat, qtyMilli);
    const lineDepositStr = multiplyEurByMilliQty(product.deposit_amount_eur, qtyMilli);
    const lineSubCents = parseEurCents(lineSubtotalStr) ?? 0n;
    const lineDepCents = parseEurCents(lineDepositStr) ?? 0n;
    subtotalCents += lineSubCents;
    depositCents += lineDepCents;

    hydratedItems.push({
      id: entry.product_id,
      product_id: entry.product_id,
      sku: product.sku,
      name: product.name,
      slug: product.slug,
      brand: product.brand,
      image_url: product.image_url,
      pricing_unit: product.pricing_unit,
      unit_display_label: product.unit_display_label,
      quantity: formatMilliQty(qtyMilli),
      substitution_pref: entry.substitution_pref ?? "ALLOW_SIMILAR",
      is_active: product.is_active,
      available_qty: product.available_qty,
      in_stock: inStock,
      low_stock: product.low_stock,
      unit_price_incl_vat: product.unit_price_incl_vat,
      deposit_amount_eur: product.deposit_amount_eur,
      tax_category: product.tax_category,
      unit_price_snapshot_eur: entry.unit_price_snapshot_eur,
      deposit_snapshot_eur: entry.deposit_snapshot_eur,
      tax_rate_snapshot: entry.tax_rate_snapshot,
      price_changed: priceChanged,
      deposit_changed: depositChanged,
      tax_rate_changed: taxRateChanged,
      unit_price_delta_eur: formatEurCents(livePriceCents - snapPriceCents),
      insufficient_stock: insufficientStock,
      warnings,
      line_subtotal_incl_vat: lineSubtotalStr,
      discount_allocated: "0.00",
      line_deposit_total: lineDepositStr,
      line_vat_amount: null,
      line_total_incl_vat: formatEurCents(lineSubCents + lineDepCents),
    });
  }

  return {
    id: null,
    customer_id: "00000000-0000-0000-0000-000000000000",
    promo_code: null,
    items: hydratedItems,
    // Matches backend CartResponse.item_count: number of distinct product lines (UNIT + KG).
    item_count: hydratedItems.length,
    availability_advisory: true,
    has_warnings: hasWarnings,
    has_price_changes: hasPriceChanges,
    has_stock_issues: hasStockIssues,
    subtotal_incl_vat: formatEurCents(subtotalCents),
    discount_amount: "0.00",
    deposit_total: formatEurCents(depositCents),
    vat_total: null,
    vat_buckets: [],
    estimated_total_incl_vat: formatEurCents(subtotalCents + depositCents),
    tax_config_confirmed: false,
    updated_at: null,
  };
}
