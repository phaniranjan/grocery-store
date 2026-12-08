import { unwrapApiResult } from "@/lib/api/client";
import { ApiClientError } from "@/lib/api/errors";
import type { BffHandlerDeps } from "@/lib/auth/bff-handlers";
import { validateSameOriginRequest } from "@/lib/auth/csrf";
import { isValidUuid } from "@/lib/catalogue/query";
import type {
  CheckoutConfirmRequest,
  CheckoutPreviewRequest,
  FulfilmentType,
} from "@/lib/checkout/types";
import { withCustomerSession } from "@/lib/customer-auth/bff-handlers";
import {
  jsonBffError,
  mapBffApiError,
  parseRequiredJsonObject,
} from "@/lib/customer-auth/bff-response";

function hasControlCharacters(value: string): boolean {
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (code <= 0x1f || (code >= 0x7f && code <= 0x9f)) {
      return true;
    }
  }
  return false;
}

function parseCheckoutPayload(
  record: Record<string, unknown>,
): { ok: true; payload: CheckoutPreviewRequest & CheckoutConfirmRequest } | { ok: false; response: Response } {
  const rawFulfilment =
    typeof record.fulfilment_type === "string"
      ? record.fulfilment_type.trim().toUpperCase()
      : "";
  if (rawFulfilment !== "DELIVERY" && rawFulfilment !== "COLLECTION") {
    return {
      ok: false,
      response: jsonBffError(
        422,
        "INVALID_FULFILMENT_TYPE",
        "fulfilment_type must be DELIVERY or COLLECTION.",
      ),
    };
  }
  const fulfilmentType = rawFulfilment as FulfilmentType;

  const slotId = typeof record.slot_id === "string" ? record.slot_id.trim() : "";
  if (!isValidUuid(slotId)) {
    return {
      ok: false,
      response: jsonBffError(422, "INVALID_SLOT_ID", "Valid slot_id UUID is required."),
    };
  }

  let addressId: string | null = null;
  if (record.address_id !== undefined && record.address_id !== null) {
    if (typeof record.address_id !== "string" || !isValidUuid(record.address_id.trim())) {
      return {
        ok: false,
        response: jsonBffError(422, "INVALID_ADDRESS_ID", "address_id must be a valid UUID."),
      };
    }
    addressId = record.address_id.trim();
  }

  if (fulfilmentType === "DELIVERY" && addressId === null) {
    return {
      ok: false,
      response: jsonBffError(
        422,
        "ADDRESS_REQUIRED",
        "address_id is required when fulfilment_type is DELIVERY.",
      ),
    };
  }
  if (fulfilmentType === "COLLECTION" && addressId !== null) {
    return {
      ok: false,
      response: jsonBffError(
        422,
        "ADDRESS_FORBIDDEN",
        "address_id must be omitted when fulfilment_type is COLLECTION.",
      ),
    };
  }

  let promoCode: string | null = null;
  if (record.promo_code !== undefined && record.promo_code !== null) {
    if (typeof record.promo_code !== "string" || record.promo_code.trim().length > 40) {
      return {
        ok: false,
        response: jsonBffError(422, "INVALID_PROMO_CODE", "Invalid promo_code value."),
      };
    }
    promoCode = record.promo_code.trim() || null;
  }

  let customerNotes: string | null = null;
  if (record.customer_notes !== undefined && record.customer_notes !== null) {
    if (typeof record.customer_notes !== "string" || record.customer_notes.trim().length > 500) {
      return {
        ok: false,
        response: jsonBffError(
          422,
          "INVALID_CUSTOMER_NOTES",
          "customer_notes cannot exceed 500 characters.",
        ),
      };
    }
    customerNotes = record.customer_notes.trim() || null;
  }

  let loyaltyPointsToRedeem = 0;
  if (record.loyalty_points_to_redeem !== undefined && record.loyalty_points_to_redeem !== null) {
    if (
      typeof record.loyalty_points_to_redeem !== "number" ||
      !Number.isInteger(record.loyalty_points_to_redeem) ||
      record.loyalty_points_to_redeem < 0
    ) {
      return {
        ok: false,
        response: jsonBffError(
          422,
          "INVALID_LOYALTY_POINTS",
          "loyalty_points_to_redeem must be a non-negative integer.",
        ),
      };
    }
    loyaltyPointsToRedeem = record.loyalty_points_to_redeem;
  }

  return {
    ok: true,
    payload: {
      fulfilment_type: fulfilmentType,
      slot_id: slotId,
      ...(addressId !== null ? { address_id: addressId } : {}),
      ...(promoCode !== null ? { promo_code: promoCode } : {}),
      loyalty_points_to_redeem: loyaltyPointsToRedeem,
      ...(customerNotes !== null ? { customer_notes: customerNotes } : {}),
    },
  };
}

export async function handleCheckoutConfigGet(
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.GET("/api/v1/checkout/config", {
          headers: { Authorization: `Bearer ${accessToken}` },
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapBffApiError(error, "Unable to load checkout configuration right now.");
      }
      return jsonBffError(
        503,
        "CHECKOUT_SERVICE_UNAVAILABLE",
        "Unable to load checkout configuration.",
      );
    }
  });
}

export async function handleCheckoutPreviewPost(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  const parsed = await parseRequiredJsonObject(request, "Invalid checkout preview payload.");
  if (!parsed.ok) {
    return parsed.response;
  }

  const validated = parseCheckoutPayload(parsed.data);
  if (!validated.ok) {
    return validated.response;
  }

  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.POST("/api/v1/checkout/preview", {
          headers: { Authorization: `Bearer ${accessToken}` },
          body: validated.payload,
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapBffApiError(error, "Unable to preview checkout right now.");
      }
      return jsonBffError(503, "CHECKOUT_SERVICE_UNAVAILABLE", "Unable to preview checkout.");
    }
  });
}

export async function handleCheckoutConfirmPost(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  const rawIdemKey = request.headers.get("Idempotency-Key");
  if (!rawIdemKey || rawIdemKey.trim().length === 0) {
    return jsonBffError(422, "MISSING_IDEMPOTENCY_KEY", "Idempotency-Key header is required.");
  }
  if (hasControlCharacters(rawIdemKey)) {
    return jsonBffError(
      422,
      "INVALID_IDEMPOTENCY_KEY",
      "Idempotency-Key header contains invalid control characters.",
    );
  }
  if (rawIdemKey.length > 128) {
    return jsonBffError(
      422,
      "INVALID_IDEMPOTENCY_KEY",
      "Idempotency-Key header cannot exceed 128 characters.",
    );
  }

  const parsed = await parseRequiredJsonObject(request, "Invalid checkout confirmation payload.");
  if (!parsed.ok) {
    return parsed.response;
  }

  const validated = parseCheckoutPayload(parsed.data);
  if (!validated.ok) {
    return validated.response;
  }

  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.POST("/api/v1/checkout/confirm", {
          headers: {
            Authorization: `Bearer ${accessToken}`,
            "Idempotency-Key": rawIdemKey,
          },
          body: validated.payload,
        }),
      );
      return Response.json(data, { status: 201, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapBffApiError(error, "Unable to confirm checkout right now.");
      }
      return jsonBffError(503, "CHECKOUT_SERVICE_UNAVAILABLE", "Unable to confirm checkout.");
    }
  });
}
