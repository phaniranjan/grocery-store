import { unwrapApiResult } from "@/lib/api/client";
import { ApiClientError } from "@/lib/api/errors";
import type { BffHandlerDeps } from "@/lib/auth/bff-handlers";
import { validateSameOriginRequest } from "@/lib/auth/csrf";
import { isValidUuid } from "@/lib/catalogue/query";
import { withCustomerSession } from "@/lib/customer-auth/bff-handlers";
import {
  jsonBffError,
  mapBffApiError,
  parseRequiredJsonObject,
} from "@/lib/customer-auth/bff-response";
import type {
  CreateCustomerAddressRequest,
  SubstitutionPreference,
  UpdateCustomerAddressRequest,
  UpdateCustomerProfileRequest,
} from "@/lib/customers/types";
import { normalizeAndValidatePhone } from "@/lib/customers/phone";

function isValidSubstitutionPref(value: unknown): value is SubstitutionPreference {
  return value === "ALLOW_SIMILAR" || value === "REFUND";
}

function readTrimmedString(value: unknown, maxLen: number): string | null {
  if (typeof value !== "string") {
    return null;
  }
  const trimmed = value.trim();
  if (!trimmed || trimmed.length > maxLen) {
    return null;
  }
  return trimmed;
}

function readOptionalNullableString(
  record: Record<string, unknown>,
  key: string,
  maxLen: number,
): { valid: true; value: string | null } | { valid: false } {
  const raw = record[key];
  if (raw === null || raw === undefined) {
    return { valid: true, value: null };
  }
  if (typeof raw !== "string") {
    return { valid: false };
  }
  const trimmed = raw.trim();
  if (trimmed.length > maxLen) {
    return { valid: false };
  }
  return { valid: true, value: trimmed || null };
}

export async function handleCustomerProfileGet(
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.GET("/api/v1/customers/me", {
          headers: { Authorization: `Bearer ${accessToken}` },
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapBffApiError(error, "Unable to load customer profile right now.");
      }
      return jsonBffError(503, "CUSTOMER_SERVICE_UNAVAILABLE", "Unable to load customer profile.");
    }
  });
}

export async function handleCustomerProfilePatch(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  const parsed = await parseRequiredJsonObject(request, "Invalid customer profile payload.");
  if (!parsed.ok) {
    return parsed.response;
  }

  const record = parsed.data;
  const body: UpdateCustomerProfileRequest = {};
  let hasField = false;

  if ("first_name" in record) {
    const val = readTrimmedString(record.first_name, 100);
    if (val === null) {
      return jsonBffError(422, "INVALID_PROFILE_UPDATE", "First name cannot be blank.");
    }
    body.first_name = val;
    hasField = true;
  }

  if ("last_name" in record) {
    const val = readTrimmedString(record.last_name, 100);
    if (val === null) {
      return jsonBffError(422, "INVALID_PROFILE_UPDATE", "Last name cannot be blank.");
    }
    body.last_name = val;
    hasField = true;
  }

  if ("phone" in record) {
    const val = readTrimmedString(record.phone, 32);
    if (val === null) {
      return jsonBffError(422, "INVALID_PROFILE_UPDATE", "Phone number is required.");
    }
    const phoneCheck = normalizeAndValidatePhone(val);
    if (!phoneCheck.ok) {
      return jsonBffError(422, "INVALID_PROFILE_UPDATE", phoneCheck.message);
    }
    body.phone = phoneCheck.normalized;
    hasField = true;
  }

  if ("default_substitution_pref" in record) {
    if (!isValidSubstitutionPref(record.default_substitution_pref)) {
      return jsonBffError(422, "INVALID_SUBSTITUTION_PREF", "Unsupported substitution preference.");
    }
    body.default_substitution_pref = record.default_substitution_pref;
    hasField = true;
  }

  if ("marketing_opt_in" in record) {
    if (typeof record.marketing_opt_in !== "boolean") {
      return jsonBffError(422, "INVALID_PROFILE_UPDATE", "marketing_opt_in must be a boolean.");
    }
    body.marketing_opt_in = record.marketing_opt_in;
    hasField = true;
  }

  if (!hasField) {
    return jsonBffError(
      422,
      "INVALID_PROFILE_UPDATE",
      "At least one profile field must be provided.",
    );
  }

  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.PATCH("/api/v1/customers/me", {
          headers: { Authorization: `Bearer ${accessToken}` },
          body,
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapBffApiError(error, "Unable to update customer profile right now.");
      }
      return jsonBffError(503, "CUSTOMER_SERVICE_UNAVAILABLE", "Unable to update profile.");
    }
  });
}

export async function handleCustomerAddressesGet(
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.GET("/api/v1/customers/me/addresses", {
          headers: { Authorization: `Bearer ${accessToken}` },
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapBffApiError(error, "Unable to load saved addresses right now.");
      }
      return jsonBffError(503, "CUSTOMER_SERVICE_UNAVAILABLE", "Unable to load saved addresses.");
    }
  });
}

export async function handleCustomerAddressCreatePost(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  const parsed = await parseRequiredJsonObject(request, "Invalid address payload.");
  if (!parsed.ok) {
    return parsed.response;
  }

  const record = parsed.data;
  const label = readTrimmedString(record.label, 64);
  const line1 = readTrimmedString(record.line_1, 200);
  const city = readTrimmedString(record.city, 100);
  const county = readTrimmedString(record.county, 64);
  const eircode = readTrimmedString(record.eircode, 16);

  if (!label || !line1 || !city || !county || !eircode) {
    return jsonBffError(
      422,
      "INVALID_ADDRESS",
      "Label, street address, city, county, and Eircode are required.",
    );
  }

  const line2 = readOptionalNullableString(record, "line_2", 200);
  const deliveryNotes = readOptionalNullableString(record, "delivery_notes", 500);
  if (!line2.valid || !deliveryNotes.valid) {
    return jsonBffError(422, "INVALID_ADDRESS", "Optional address fields exceed limits or type.");
  }

  if (record.is_default !== undefined && typeof record.is_default !== "boolean") {
    return jsonBffError(422, "INVALID_ADDRESS", "is_default must be a boolean.");
  }

  const body: CreateCustomerAddressRequest = {
    label,
    line_1: line1,
    line_2: line2.value,
    city,
    county,
    eircode,
    delivery_notes: deliveryNotes.value,
    is_default: Boolean(record.is_default ?? false),
  };

  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.POST("/api/v1/customers/me/addresses", {
          headers: { Authorization: `Bearer ${accessToken}` },
          body,
        }),
      );
      return Response.json(data, { status: 201, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapBffApiError(error, "Unable to save delivery address right now.");
      }
      return jsonBffError(503, "CUSTOMER_SERVICE_UNAVAILABLE", "Unable to save delivery address.");
    }
  });
}

export async function handleCustomerAddressPatch(
  request: Request,
  addressId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  if (!isValidUuid(addressId)) {
    return jsonBffError(400, "INVALID_ADDRESS_ID", "Invalid address identifier.");
  }

  const parsed = await parseRequiredJsonObject(request, "Invalid address update payload.");
  if (!parsed.ok) {
    return parsed.response;
  }

  const record = parsed.data;
  const body: UpdateCustomerAddressRequest = {};
  let hasField = false;

  if ("label" in record) {
    const val = readTrimmedString(record.label, 64);
    if (!val) {
      return jsonBffError(422, "INVALID_ADDRESS", "Address label cannot be blank.");
    }
    body.label = val;
    hasField = true;
  }
  if ("line_1" in record) {
    const val = readTrimmedString(record.line_1, 200);
    if (!val) {
      return jsonBffError(422, "INVALID_ADDRESS", "Address line 1 cannot be blank.");
    }
    body.line_1 = val;
    hasField = true;
  }
  if ("line_2" in record) {
    const line2 = readOptionalNullableString(record, "line_2", 200);
    if (!line2.valid) {
      return jsonBffError(422, "INVALID_ADDRESS", "Invalid address line 2.");
    }
    body.line_2 = line2.value;
    hasField = true;
  }
  if ("city" in record) {
    const val = readTrimmedString(record.city, 100);
    if (!val) {
      return jsonBffError(422, "INVALID_ADDRESS", "City cannot be blank.");
    }
    body.city = val;
    hasField = true;
  }
  if ("county" in record) {
    const val = readTrimmedString(record.county, 64);
    if (!val) {
      return jsonBffError(422, "INVALID_ADDRESS", "County cannot be blank.");
    }
    body.county = val;
    hasField = true;
  }
  if ("eircode" in record) {
    const val = readTrimmedString(record.eircode, 16);
    if (!val) {
      return jsonBffError(422, "INVALID_ADDRESS", "Eircode cannot be blank.");
    }
    body.eircode = val;
    hasField = true;
  }
  if ("delivery_notes" in record) {
    const notes = readOptionalNullableString(record, "delivery_notes", 500);
    if (!notes.valid) {
      return jsonBffError(422, "INVALID_ADDRESS", "Invalid delivery notes.");
    }
    body.delivery_notes = notes.value;
    hasField = true;
  }
  if ("is_default" in record) {
    if (typeof record.is_default !== "boolean") {
      return jsonBffError(422, "INVALID_ADDRESS", "is_default must be a boolean.");
    }
    body.is_default = record.is_default;
    hasField = true;
  }

  if (!hasField) {
    return jsonBffError(422, "INVALID_ADDRESS", "At least one address field must be provided.");
  }

  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.PATCH("/api/v1/customers/me/addresses/{address_id}", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { path: { address_id: addressId } },
          body,
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapBffApiError(error, "Unable to update delivery address right now.");
      }
      return jsonBffError(503, "CUSTOMER_SERVICE_UNAVAILABLE", "Unable to update address.");
    }
  });
}

export async function handleCustomerAddressDelete(
  request: Request,
  addressId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  if (!isValidUuid(addressId)) {
    return jsonBffError(400, "INVALID_ADDRESS_ID", "Invalid address identifier.");
  }

  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      await unwrapApiResult(
        client.DELETE("/api/v1/customers/me/addresses/{address_id}", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { path: { address_id: addressId } },
        }),
      );
      return new Response(null, { status: 204, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapBffApiError(error, "Unable to delete delivery address right now.");
      }
      return jsonBffError(503, "CUSTOMER_SERVICE_UNAVAILABLE", "Unable to delete address.");
    }
  });
}
