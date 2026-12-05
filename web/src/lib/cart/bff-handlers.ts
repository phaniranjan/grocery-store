import { unwrapApiResult } from "@/lib/api/client";
import { ApiClientError } from "@/lib/api/errors";
import type { BffHandlerDeps } from "@/lib/auth/bff-handlers";
import { validateSameOriginRequest } from "@/lib/auth/csrf";
import { isValidUuid } from "@/lib/catalogue/query";
import type {
  CartItemAddRequest,
  CartItemUpdateRequest,
  CartMergeItemRequest,
  SubstitutionPreference,
} from "@/lib/cart/types";
import { withCustomerSession } from "@/lib/customer-auth/bff-handlers";

function jsonCartError(
  status: number,
  code: string,
  message: string,
  details?: unknown,
): Response {
  return Response.json(
    {
      error: {
        code,
        message,
        ...(details !== undefined ? { details } : {}),
      },
    },
    { status, headers: { "Cache-Control": "no-store" } },
  );
}

function mapCartApiError(error: ApiClientError, fallbackMessage: string): Response {
  const status = error.status === 0 ? 503 : error.status;
  return jsonCartError(
    status,
    error.code,
    error.status === 0 ? fallbackMessage : error.message,
    error.details ?? undefined,
  );
}

function isValidSubstitutionPref(value: unknown): value is SubstitutionPreference {
  return value === "ALLOW_SIMILAR" || value === "REFUND";
}

function parsePositiveQtyValue(raw: unknown): string | number | null {
  if (typeof raw === "number") {
    if (!Number.isFinite(raw) || raw <= 0) {
      return null;
    }
    return String(raw);
  }
  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (!trimmed) {
      return null;
    }
    return trimmed;
  }
  return null;
}

export async function handleCartGet(
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.GET("/api/v1/cart", {
          headers: { Authorization: `Bearer ${accessToken}` },
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapCartApiError(error, "Unable to load your shopping cart right now.");
      }
      return jsonCartError(503, "CART_SERVICE_UNAVAILABLE", "Unable to load shopping cart.");
    }
  });
}

export async function handleCartClearDelete(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonCartError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.DELETE("/api/v1/cart", {
          headers: { Authorization: `Bearer ${accessToken}` },
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapCartApiError(error, "Unable to clear your shopping cart right now.");
      }
      return jsonCartError(503, "CART_SERVICE_UNAVAILABLE", "Unable to clear shopping cart.");
    }
  });
}

export async function handleCartItemAddPost(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonCartError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  let rawBody: unknown;
  try {
    rawBody = await request.json();
  } catch {
    return jsonCartError(400, "INVALID_REQUEST", "Invalid JSON payload.");
  }

  if (typeof rawBody !== "object" || rawBody === null) {
    return jsonCartError(400, "INVALID_REQUEST", "Invalid cart item payload.");
  }

  const record = rawBody as Record<string, unknown>;
  const productId = typeof record.product_id === "string" ? record.product_id.trim() : "";
  if (!isValidUuid(productId)) {
    return jsonCartError(400, "INVALID_PRODUCT_ID", "Invalid product identifier.");
  }

  const qty = parsePositiveQtyValue(record.quantity);
  if (qty === null) {
    return jsonCartError(422, "INVALID_QUANTITY", "Quantity must be greater than zero.");
  }

  const body: CartItemAddRequest = {
    product_id: productId,
    quantity: qty,
  };

  if (record.substitution_pref !== undefined && record.substitution_pref !== null) {
    if (!isValidSubstitutionPref(record.substitution_pref)) {
      return jsonCartError(422, "INVALID_SUBSTITUTION_PREF", "Unsupported substitution preference.");
    }
    body.substitution_pref = record.substitution_pref;
  }

  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.POST("/api/v1/cart/items", {
          headers: { Authorization: `Bearer ${accessToken}` },
          body,
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapCartApiError(error, "Unable to add item to cart right now.");
      }
      return jsonCartError(503, "CART_SERVICE_UNAVAILABLE", "Unable to add item to cart.");
    }
  });
}

export async function handleCartItemUpdatePatch(
  request: Request,
  productId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonCartError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  if (!isValidUuid(productId)) {
    return jsonCartError(400, "INVALID_PRODUCT_ID", "Invalid product identifier.");
  }

  let rawBody: unknown;
  try {
    rawBody = await request.json();
  } catch {
    return jsonCartError(400, "INVALID_REQUEST", "Invalid JSON payload.");
  }

  if (typeof rawBody !== "object" || rawBody === null) {
    return jsonCartError(400, "INVALID_REQUEST", "Invalid update payload.");
  }

  const record = rawBody as Record<string, unknown>;
  const body: CartItemUpdateRequest = {};
  let hasField = false;

  if ("quantity" in record) {
    const qty = parsePositiveQtyValue(record.quantity);
    if (qty === null) {
      return jsonCartError(422, "INVALID_QUANTITY", "Quantity must be greater than zero.");
    }
    body.quantity = qty;
    hasField = true;
  }

  if ("substitution_pref" in record) {
    if (!isValidSubstitutionPref(record.substitution_pref)) {
      return jsonCartError(422, "INVALID_SUBSTITUTION_PREF", "Unsupported substitution preference.");
    }
    body.substitution_pref = record.substitution_pref;
    hasField = true;
  }

  if (!hasField) {
    return jsonCartError(422, "INVALID_REQUEST", "At least one update field must be provided.");
  }

  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.PATCH("/api/v1/cart/items/{product_id}", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { path: { product_id: productId } },
          body,
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapCartApiError(error, "Unable to update cart item right now.");
      }
      return jsonCartError(503, "CART_SERVICE_UNAVAILABLE", "Unable to update cart item.");
    }
  });
}

export async function handleCartItemRemoveDelete(
  request: Request,
  productId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonCartError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  if (!isValidUuid(productId)) {
    return jsonCartError(400, "INVALID_PRODUCT_ID", "Invalid product identifier.");
  }

  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.DELETE("/api/v1/cart/items/{product_id}", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { path: { product_id: productId } },
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapCartApiError(error, "Unable to remove item from cart right now.");
      }
      return jsonCartError(503, "CART_SERVICE_UNAVAILABLE", "Unable to remove item from cart.");
    }
  });
}

export async function handleCartMergePost(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonCartError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  let rawBody: unknown;
  try {
    rawBody = await request.json();
  } catch {
    return jsonCartError(400, "INVALID_REQUEST", "Invalid JSON payload.");
  }

  if (
    typeof rawBody !== "object" ||
    rawBody === null ||
    !Array.isArray((rawBody as { items?: unknown }).items)
  ) {
    return jsonCartError(400, "INVALID_REQUEST", "Cart merge items list is required.");
  }

  const rawItems = (rawBody as { items: unknown[] }).items;
  if (rawItems.length > 200) {
    return jsonCartError(422, "INVALID_REQUEST", "Too many items in guest cart merge.");
  }

  const validatedItems: CartMergeItemRequest[] = [];
  for (const item of rawItems) {
    if (typeof item !== "object" || item === null) {
      return jsonCartError(422, "INVALID_REQUEST", "Invalid cart merge item.");
    }
    const rec = item as Record<string, unknown>;
    const pid = typeof rec.product_id === "string" ? rec.product_id.trim() : "";
    const qty = parsePositiveQtyValue(rec.quantity);
    if (!isValidUuid(pid) || qty === null) {
      return jsonCartError(422, "INVALID_REQUEST", "Invalid product_id or quantity in merge payload.");
    }
    const mergedItem: CartMergeItemRequest = { product_id: pid, quantity: qty };
    if (rec.substitution_pref !== undefined && rec.substitution_pref !== null) {
      if (!isValidSubstitutionPref(rec.substitution_pref)) {
        return jsonCartError(422, "INVALID_SUBSTITUTION_PREF", "Unsupported substitution preference.");
      }
      mergedItem.substitution_pref = rec.substitution_pref;
    }
    validatedItems.push(mergedItem);
  }

  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.POST("/api/v1/cart/merge", {
          headers: { Authorization: `Bearer ${accessToken}` },
          body: { items: validatedItems },
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapCartApiError(error, "Unable to merge guest cart items right now.");
      }
      return jsonCartError(503, "CART_SERVICE_UNAVAILABLE", "Unable to merge guest cart.");
    }
  });
}

export async function handleCartPromoApplyPost(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonCartError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  let rawBody: unknown;
  try {
    rawBody = await request.json();
  } catch {
    return jsonCartError(400, "INVALID_REQUEST", "Invalid JSON payload.");
  }

  if (typeof rawBody !== "object" || rawBody === null || Array.isArray(rawBody)) {
    return jsonCartError(400, "INVALID_REQUEST", "Invalid promotion payload.");
  }

  const rawCode = (rawBody as Record<string, unknown>).code;
  const code = typeof rawCode === "string" ? rawCode.trim() : "";
  if (!code || code.length > 40) {
    return jsonCartError(422, "INVALID_PROMO_CODE", "Please enter a valid promotion code.");
  }

  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.POST("/api/v1/cart/promo", {
          headers: { Authorization: `Bearer ${accessToken}` },
          body: { code },
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapCartApiError(error, "Unable to apply promotion code right now.");
      }
      return jsonCartError(503, "CART_SERVICE_UNAVAILABLE", "Unable to apply promotion code.");
    }
  });
}

export async function handleCartPromoRemoveDelete(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonCartError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.DELETE("/api/v1/cart/promo", {
          headers: { Authorization: `Bearer ${accessToken}` },
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapCartApiError(error, "Unable to remove promotion code right now.");
      }
      return jsonCartError(503, "CART_SERVICE_UNAVAILABLE", "Unable to remove promotion code.");
    }
  });
}
