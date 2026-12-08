import { unwrapApiResult } from "@/lib/api/client";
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
import type {
  AdminLoyaltyAdjustmentRequest,
  LoyaltyConfigUpdateRequest,
  LoyaltyTransactionType,
} from "@/lib/loyalty/types";

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const VALID_TXN_TYPES: ReadonlySet<string> = new Set<LoyaltyTransactionType>([
  "EARN",
  "REDEEM",
  "REDEEM_RESTORE",
  "EARN_REVERSAL",
  "ADMIN_ADJUSTMENT",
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

function parseTxnType(raw: string | null): LoyaltyTransactionType | undefined {
  const trimmed = raw?.trim();
  if (!trimmed || !VALID_TXN_TYPES.has(trimmed)) {
    return undefined;
  }
  return trimmed as LoyaltyTransactionType;
}

export async function handleCustomerLoyaltyAccountGet(
  rawCookie: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  return withCustomerSession(rawCookie, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.GET("/api/v1/loyalty/account", {
          headers: { Authorization: `Bearer ${accessToken}` },
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      return mapError(error, "LOYALTY_UNAVAILABLE", "Unable to load loyalty wallet.");
    }
  });
}

export async function handleCustomerLoyaltyTransactionsGet(
  request: Request,
  rawCookie: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const transactionType = parseTxnType(url.searchParams.get("transaction_type"));
  const limit = parseNonNegativeInt(url.searchParams.get("limit"), 20);
  const offset = parseNonNegativeInt(url.searchParams.get("offset"), 0);

  return withCustomerSession(rawCookie, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.GET("/api/v1/loyalty/transactions", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: {
            query: {
              ...(transactionType ? { transaction_type: transactionType } : {}),
              limit,
              offset,
            },
          },
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      return mapError(
        error,
        "LOYALTY_TRANSACTIONS_UNAVAILABLE",
        "Unable to load loyalty transactions.",
      );
    }
  });
}

export async function handleAdminLoyaltyConfigGet(
  rawCookie: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  return withAdminSession(
    rawCookie,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/loyalty/config", {
            headers: { Authorization: `Bearer ${accessToken}` },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        return mapError(
          error,
          "ADMIN_LOYALTY_CONFIG_UNAVAILABLE",
          "Unable to load loyalty settings.",
        );
      }
    },
  );
}

export async function handleAdminLoyaltyConfigPatch(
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
          client.PATCH("/api/v1/admin/loyalty/config", {
            headers: {
              Authorization: `Bearer ${accessToken}`,
              ...forwardedHeaders,
            },
            body: parsedBody.data as unknown as LoyaltyConfigUpdateRequest,
          }),
        );
        return Response.json(data, { status: 200 });
      } catch (error) {
        return mapError(
          error,
          "ADMIN_LOYALTY_CONFIG_UPDATE_FAILED",
          "Unable to update loyalty settings.",
        );
      }
    },
  );
}

export async function handleAdminLoyaltyCustomersGet(
  request: Request,
  rawCookie: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const q = url.searchParams.get("q")?.trim() || undefined;
  const limit = parseNonNegativeInt(url.searchParams.get("limit"), 25);
  const offset = parseNonNegativeInt(url.searchParams.get("offset"), 0);

  return withAdminSession(
    rawCookie,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/loyalty/customers", {
            headers: { Authorization: `Bearer ${accessToken}` },
            params: {
              query: {
                ...(q ? { q } : {}),
                limit,
                offset,
              },
            },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        return mapError(
          error,
          "ADMIN_LOYALTY_CUSTOMERS_UNAVAILABLE",
          "Unable to load customer loyalty balances.",
        );
      }
    },
  );
}

export async function handleAdminLoyaltyCustomerDetailGet(
  request: Request,
  rawCookie: string | undefined,
  customerId: string,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!UUID_PATTERN.test(customerId)) {
    return jsonBffError(422, "INVALID_CUSTOMER_ID", "Invalid customer ID format.");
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
          client.GET("/api/v1/admin/loyalty/customers/{customer_id}", {
            headers: { Authorization: `Bearer ${accessToken}` },
            params: {
              path: { customer_id: customerId },
              query: { limit, offset },
            },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        return mapError(
          error,
          "ADMIN_LOYALTY_CUSTOMER_DETAIL_UNAVAILABLE",
          "Unable to load customer loyalty history.",
        );
      }
    },
  );
}

export async function handleAdminLoyaltyAdjustmentPost(
  request: Request,
  rawCookie: string | undefined,
  customerId: string,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }
  if (!UUID_PATTERN.test(customerId)) {
    return jsonBffError(422, "INVALID_CUSTOMER_ID", "Invalid customer ID format.");
  }

  const idempotencyKey = request.headers.get("Idempotency-Key")?.trim();
  if (!idempotencyKey) {
    return jsonBffError(422, "MISSING_IDEMPOTENCY_KEY", "Idempotency-Key header is required.");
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
          client.POST("/api/v1/admin/loyalty/customers/{customer_id}/adjustments", {
            headers: {
              Authorization: `Bearer ${accessToken}`,
              "Idempotency-Key": idempotencyKey,
              ...forwardedHeaders,
            },
            params: { path: { customer_id: customerId } },
            body: parsedBody.data as unknown as AdminLoyaltyAdjustmentRequest,
          }),
        );
        return Response.json(data, { status: 201 });
      } catch (error) {
        return mapError(
          error,
          "ADMIN_LOYALTY_ADJUSTMENT_FAILED",
          "Unable to apply loyalty points adjustment.",
        );
      }
    },
  );
}
