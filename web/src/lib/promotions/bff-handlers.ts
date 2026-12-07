import { createApiClient, unwrapApiResult } from "@/lib/api/client";
import { ApiClientError } from "@/lib/api/errors";
import { withAdminSession, type BffHandlerDeps } from "@/lib/auth/bff-handlers";
import { extractForwardedClientHeaders, validateSameOriginRequest } from "@/lib/auth/csrf";
import { MANAGER_ROLES } from "@/lib/auth/roles";
import { withCustomerSession } from "@/lib/customer-auth/bff-handlers";
import {
  jsonBffError,
  mapBffApiError,
  parseRequiredJsonObject,
} from "@/lib/customer-auth/bff-response";
import { getServerApiBaseUrl } from "@/lib/env";
import type {
  PromotionCreateRequest,
  PromotionLifecycleStatus,
  PromotionUpdateRequest,
  PromoValidateRequest,
} from "@/lib/promotions/types";

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const VALID_LIFECYCLE_STATUSES: ReadonlySet<string> = new Set<PromotionLifecycleStatus>([
  "LIVE",
  "SCHEDULED",
  "EXPIRED",
  "EXHAUSTED",
  "INACTIVE",
]);

function mapError(error: unknown, code: string, fallback: string): Response {
  if (error instanceof ApiClientError) {
    return mapBffApiError(error, fallback);
  }
  return jsonBffError(503, code, fallback);
}

function parseNonNegativeInt(raw: string | null, fallback: number): number {
  if (!raw) {
    return fallback;
  }
  const parsed = Number.parseInt(raw, 10);
  if (!Number.isFinite(parsed) || parsed < 0) {
    return fallback;
  }
  return parsed;
}

function parseOptionalBoolean(raw: string | null): boolean | undefined {
  if (raw === "true") {
    return true;
  }
  if (raw === "false") {
    return false;
  }
  return undefined;
}

function parseLifecycleStatus(raw: string | null): PromotionLifecycleStatus | undefined {
  const trimmed = raw?.trim();
  if (!trimmed || !VALID_LIFECYCLE_STATUSES.has(trimmed)) {
    return undefined;
  }
  return trimmed as PromotionLifecycleStatus;
}

export async function handleAdminPromotionsGet(
  request: Request,
  rawCookie: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const isActive = parseOptionalBoolean(url.searchParams.get("is_active"));
  const status = parseLifecycleStatus(url.searchParams.get("status"));
  const code = url.searchParams.get("code")?.trim() || undefined;
  const limit = parseNonNegativeInt(url.searchParams.get("limit"), 50);
  const offset = parseNonNegativeInt(url.searchParams.get("offset"), 0);

  return withAdminSession(
    rawCookie,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/promotions", {
            headers: { Authorization: `Bearer ${accessToken}` },
            params: {
              query: {
                ...(isActive !== undefined ? { is_active: isActive } : {}),
                ...(status ? { status } : {}),
                ...(code ? { code } : {}),
                limit,
                offset,
              },
            },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (err) {
        return mapError(err, "ADMIN_PROMOTIONS_UNAVAILABLE", "Unable to load promotions.");
      }
    },
  );
}

export async function handleAdminPromotionsPost(
  request: Request,
  rawCookie: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  const parsedBody = await parseRequiredJsonObject(request, "Invalid JSON request body.");
  if (!parsedBody.ok) {
    return parsedBody.response;
  }

  const forwardedHeaders = extractForwardedClientHeaders(request);

  return withAdminSession(
    rawCookie,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.POST("/api/v1/admin/promotions", {
            headers: {
              Authorization: `Bearer ${accessToken}`,
              ...forwardedHeaders,
            },
            body: parsedBody.data as unknown as PromotionCreateRequest,
          }),
        );
        return Response.json(data, { status: 201 });
      } catch (err) {
        return mapError(err, "ADMIN_PROMOTION_CREATE_FAILED", "Unable to create promotion.");
      }
    },
  );
}

export async function handleAdminPromotionDetailGet(
  _request: Request,
  rawCookie: string | undefined,
  promotionId: string,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!UUID_PATTERN.test(promotionId)) {
    return jsonBffError(422, "INVALID_PROMOTION_ID", "Invalid promotion ID format.");
  }

  return withAdminSession(
    rawCookie,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/promotions/{promotion_id}", {
            headers: { Authorization: `Bearer ${accessToken}` },
            params: { path: { promotion_id: promotionId } },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (err) {
        return mapError(
          err,
          "ADMIN_PROMOTION_DETAIL_UNAVAILABLE",
          "Unable to load promotion details.",
        );
      }
    },
  );
}

export async function handleAdminPromotionPatch(
  request: Request,
  rawCookie: string | undefined,
  promotionId: string,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }
  if (!UUID_PATTERN.test(promotionId)) {
    return jsonBffError(422, "INVALID_PROMOTION_ID", "Invalid promotion ID format.");
  }

  const parsedBody = await parseRequiredJsonObject(request, "Invalid JSON request body.");
  if (!parsedBody.ok) {
    return parsedBody.response;
  }

  const forwardedHeaders = extractForwardedClientHeaders(request);

  return withAdminSession(
    rawCookie,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.PATCH("/api/v1/admin/promotions/{promotion_id}", {
            headers: {
              Authorization: `Bearer ${accessToken}`,
              ...forwardedHeaders,
            },
            params: { path: { promotion_id: promotionId } },
            body: parsedBody.data as unknown as PromotionUpdateRequest,
          }),
        );
        return Response.json(data, { status: 200 });
      } catch (err) {
        return mapError(err, "ADMIN_PROMOTION_UPDATE_FAILED", "Unable to update promotion.");
      }
    },
  );
}

export async function handleAdminPromotionRedemptionsGet(
  request: Request,
  rawCookie: string | undefined,
  promotionId: string,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!UUID_PATTERN.test(promotionId)) {
    return jsonBffError(422, "INVALID_PROMOTION_ID", "Invalid promotion ID format.");
  }

  const url = new URL(request.url);
  const limit = parseNonNegativeInt(url.searchParams.get("limit"), 20);
  const offset = parseNonNegativeInt(url.searchParams.get("offset"), 0);

  return withAdminSession(
    rawCookie,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/promotions/{promotion_id}/redemptions", {
            headers: { Authorization: `Bearer ${accessToken}` },
            params: {
              path: { promotion_id: promotionId },
              query: { limit, offset },
            },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (err) {
        return mapError(
          err,
          "ADMIN_PROMOTION_REDEMPTIONS_UNAVAILABLE",
          "Unable to load promotion redemptions.",
        );
      }
    },
  );
}

export async function handleCustomerActivePromotionsGet(
  _request: Request,
  rawCookie: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (rawCookie) {
    const authedResp = await withCustomerSession(rawCookie, deps, async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/promotions/active", {
            headers: { Authorization: `Bearer ${accessToken}` },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (err) {
        return mapError(err, "PROMOTIONS_UNAVAILABLE", "Unable to load active promotions.");
      }
    });
    if (authedResp.status !== 401) {
      return authedResp;
    }
  }

  try {
    const client = createApiClient({
      baseUrl: deps.apiBaseUrl ?? getServerApiBaseUrl(),
      fetch: deps.fetch,
    });
    const data = await unwrapApiResult(client.GET("/api/v1/promotions/active"));
    return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
  } catch (err) {
    return mapError(err, "PROMOTIONS_UNAVAILABLE", "Unable to load active promotions.");
  }
}

export async function handleCustomerPromoValidatePost(
  request: Request,
  rawCookie: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  const parsedBody = await parseRequiredJsonObject(request, "Invalid JSON request body.");
  if (!parsedBody.ok) {
    return parsedBody.response;
  }

  return withCustomerSession(rawCookie, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.POST("/api/v1/promotions/validate", {
          headers: { Authorization: `Bearer ${accessToken}` },
          body: parsedBody.data as unknown as PromoValidateRequest,
        }),
      );
      return Response.json(data, { status: 200 });
    } catch (err) {
      return mapError(err, "PROMO_VALIDATE_FAILED", "Unable to validate promotion code.");
    }
  });
}
