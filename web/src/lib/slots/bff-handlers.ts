import { createApiClient, unwrapApiResult } from "@/lib/api/client";
import { ApiClientError } from "@/lib/api/errors";
import type { CatalogueApiDeps } from "@/lib/catalogue/api";
import { jsonBffError, mapBffApiError } from "@/lib/customer-auth/bff-response";
import { getServerApiBaseUrl } from "@/lib/env";
import type { FulfilmentType } from "@/lib/slots/types";

const ISO_DATE_PATTERN = /^\d{4}-\d{2}-\d{2}$/;
const NON_NEGATIVE_EUR_PATTERN = /^\d+(?:\.\d{1,2})?$/;

function parseFulfilmentType(raw: string | null): FulfilmentType | null | "INVALID" {
  if (raw === null || !raw.trim()) {
    return null;
  }
  const normalized = raw.trim().toUpperCase();
  if (normalized === "DELIVERY" || normalized === "COLLECTION") {
    return normalized;
  }
  return "INVALID";
}

function parseOptionalIsoDate(raw: string | null): string | null | "INVALID" {
  if (raw === null || !raw.trim()) {
    return null;
  }
  const trimmed = raw.trim();
  if (!ISO_DATE_PATTERN.test(trimmed)) {
    return "INVALID";
  }
  const parsed = Date.parse(`${trimmed}T00:00:00Z`);
  return Number.isNaN(parsed) ? "INVALID" : trimmed;
}

function parseSubtotalParam(raw: string | null): string | "INVALID" {
  if (raw === null || !raw.trim()) {
    return "0.00";
  }
  const trimmed = raw.trim();
  return NON_NEGATIVE_EUR_PATTERN.test(trimmed) ? trimmed : "INVALID";
}

export async function handleSlotsGet(
  request: Request,
  deps: CatalogueApiDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const slotType = parseFulfilmentType(url.searchParams.get("type"));
  if (slotType === "INVALID") {
    return jsonBffError(422, "INVALID_FULFILMENT_TYPE", "type must be DELIVERY or COLLECTION.");
  }

  const fromDate = parseOptionalIsoDate(url.searchParams.get("from"));
  const toDate = parseOptionalIsoDate(url.searchParams.get("to"));
  if (fromDate === "INVALID" || toDate === "INVALID") {
    return jsonBffError(422, "INVALID_DATE", "Date filters must use YYYY-MM-DD format.");
  }

  const rawEircode = url.searchParams.get("eircode");
  const eircode = rawEircode?.trim() || null;
  if (eircode && eircode.length > 16) {
    return jsonBffError(422, "INVALID_EIRCODE", "Eircode filter cannot exceed 16 characters.");
  }

  const subtotal = parseSubtotalParam(url.searchParams.get("merchandise_subtotal_incl_vat"));
  if (subtotal === "INVALID") {
    return jsonBffError(
      422,
      "INVALID_SUBTOTAL",
      "merchandise_subtotal_incl_vat must be a non-negative EUR decimal.",
    );
  }

  const client = createApiClient({
    baseUrl: deps.apiBaseUrl ?? getServerApiBaseUrl(),
    fetch: deps.fetch,
  });

  try {
    const data = await unwrapApiResult(
      client.GET("/api/v1/slots", {
        params: {
          query: {
            type: slotType,
            from: fromDate,
            to: toDate,
            eircode,
            merchandise_subtotal_incl_vat: subtotal,
          },
        },
      }),
    );
    return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
  } catch (error) {
    if (error instanceof ApiClientError) {
      return mapBffApiError(error, "Unable to load delivery and collection slots right now.");
    }
    return jsonBffError(503, "SLOTS_SERVICE_UNAVAILABLE", "Unable to load slots.");
  }
}

export async function handleSlotServiceabilityGet(
  request: Request,
  deps: CatalogueApiDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const parsedType = parseFulfilmentType(url.searchParams.get("type"));
  if (parsedType === "INVALID") {
    return jsonBffError(422, "INVALID_FULFILMENT_TYPE", "type must be DELIVERY or COLLECTION.");
  }
  const slotType: FulfilmentType = parsedType ?? "DELIVERY";

  const rawEircode = url.searchParams.get("eircode");
  const eircode = rawEircode?.trim() || null;
  if (eircode && eircode.length > 16) {
    return jsonBffError(422, "INVALID_EIRCODE", "Eircode cannot exceed 16 characters.");
  }

  const subtotal = parseSubtotalParam(url.searchParams.get("merchandise_subtotal_incl_vat"));
  if (subtotal === "INVALID") {
    return jsonBffError(
      422,
      "INVALID_SUBTOTAL",
      "merchandise_subtotal_incl_vat must be a non-negative EUR decimal.",
    );
  }

  const client = createApiClient({
    baseUrl: deps.apiBaseUrl ?? getServerApiBaseUrl(),
    fetch: deps.fetch,
  });

  try {
    const data = await unwrapApiResult(
      client.GET("/api/v1/slots/serviceability", {
        params: {
          query: {
            type: slotType,
            eircode,
            merchandise_subtotal_incl_vat: subtotal,
          },
        },
      }),
    );
    return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
  } catch (error) {
    if (error instanceof ApiClientError) {
      return mapBffApiError(error, "Unable to check Eircode serviceability right now.");
    }
    return jsonBffError(
      503,
      "SLOTS_SERVICE_UNAVAILABLE",
      "Unable to check delivery serviceability.",
    );
  }
}
