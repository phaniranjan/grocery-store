import { unwrapApiResult } from "@/lib/api/client";
import { ApiClientError } from "@/lib/api/errors";
import { withAdminSession, type BffHandlerDeps } from "@/lib/auth/bff-handlers";
import { extractForwardedClientHeaders, validateSameOriginRequest } from "@/lib/auth/csrf";
import { MANAGER_ROLES } from "@/lib/auth/roles";
import { withCustomerSession } from "@/lib/customer-auth/bff-handlers";
import {
  jsonBffError,
  mapBffApiError,
  parseOptionalJsonObject,
} from "@/lib/customer-auth/bff-response";
import type {
  AdminManualRefundRequest,
  AdminReturnCreateRequest,
  RefundRequestApproveRequest,
  RefundRequestCreateRequest,
  RefundRequestDecisionRequest,
  RefundRequestReviewRequest,
  RefundRequestStatus,
  RefundStatus,
  ReturnCreateRequest,
  ReturnDecisionRequest,
  ReturnInspectRequest,
  ReturnReceiveRequest,
  ReturnStatus,
} from "@/lib/returns-refunds/types";

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const VALID_REFUND_REQUEST_STATUSES: ReadonlySet<string> = new Set<RefundRequestStatus>([
  "REQUESTED",
  "UNDER_REVIEW",
  "APPROVED",
  "REFUNDED",
  "REJECTED",
  "CANCELLED",
]);

const VALID_RETURN_STATUSES: ReadonlySet<string> = new Set<ReturnStatus>([
  "REQUESTED",
  "AUTHORIZED",
  "RECEIVED",
  "INSPECTED",
  "REJECTED",
  "CANCELLED",
]);

const VALID_REFUND_STATUSES: ReadonlySet<string> = new Set<RefundStatus>([
  "PENDING",
  "SUCCEEDED",
  "FAILED",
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

function parseEnumParam<T extends string>(
  raw: string | null,
  validSet: ReadonlySet<string>,
): T | undefined {
  const trimmed = raw?.trim();
  if (!trimmed || !validSet.has(trimmed)) {
    return undefined;
  }
  return trimmed as T;
}

function parseOptionalUuid(raw: string | null): string | undefined {
  const trimmed = raw?.trim();
  if (!trimmed || !UUID_PATTERN.test(trimmed)) {
    return undefined;
  }
  return trimmed;
}

function validateMutationOrigin(request: Request): Response | null {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }
  return null;
}

function validateUuid(value: string, code: string, label: string): Response | null {
  if (!UUID_PATTERN.test(value)) {
    return jsonBffError(400, code, `Invalid ${label} identifier.`);
  }
  return null;
}

function resolveIdempotencyKey(request: Request): string {
  const provided = request.headers.get("Idempotency-Key")?.trim();
  if (provided) {
    return provided.slice(0, 128);
  }
  return crypto.randomUUID();
}

async function parseRequiredJsonBody<T>(request: Request, errorMsg: string): Promise<T | Response> {
  let raw: unknown;
  try {
    raw = await request.json();
  } catch {
    return jsonBffError(400, "INVALID_JSON_BODY", errorMsg);
  }
  if (typeof raw !== "object" || raw === null || Array.isArray(raw)) {
    return jsonBffError(400, "INVALID_JSON_BODY", errorMsg);
  }
  return raw as T;
}

// ---------------------------------------------------------------------------
// Customer Storefront BFF Handlers
// ---------------------------------------------------------------------------

export async function handleCustomerRefundRequestsGet(
  orderId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const invalid = validateUuid(orderId, "INVALID_ORDER_ID", "order");
  if (invalid) {
    return invalid;
  }
  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.GET("/api/v1/orders/{order_id}/refund-requests", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { path: { order_id: orderId } },
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      return mapError(error, "REFUND_REQUESTS_UNAVAILABLE", "Unable to load refund requests.");
    }
  });
}

export async function handleCustomerRefundRequestPost(
  request: Request,
  orderId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const originErr = validateMutationOrigin(request);
  if (originErr) {
    return originErr;
  }
  const invalid = validateUuid(orderId, "INVALID_ORDER_ID", "order");
  if (invalid) {
    return invalid;
  }
  const body = await parseRequiredJsonBody<RefundRequestCreateRequest>(
    request,
    "Invalid refund request payload.",
  );
  if (body instanceof Response) {
    return body;
  }
  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.POST("/api/v1/orders/{order_id}/refund-requests", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { path: { order_id: orderId } },
          body,
        }),
      );
      return Response.json(data, { status: 201, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      return mapError(error, "REFUND_REQUEST_CREATE_FAILED", "Unable to submit refund request.");
    }
  });
}

export async function handleCustomerRefundRequestCancelPost(
  request: Request,
  requestId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const originErr = validateMutationOrigin(request);
  if (originErr) {
    return originErr;
  }
  const invalid = validateUuid(requestId, "INVALID_REQUEST_ID", "refund request");
  if (invalid) {
    return invalid;
  }
  const parsed = await parseOptionalJsonObject(request, "Invalid cancellation payload.");
  if (!parsed.ok) {
    return parsed.response;
  }
  const body = parsed.data as RefundRequestDecisionRequest;
  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.POST("/api/v1/refund-requests/{request_id}/cancel", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { path: { request_id: requestId } },
          body,
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      return mapError(error, "REFUND_REQUEST_CANCEL_FAILED", "Unable to cancel refund request.");
    }
  });
}

export async function handleCustomerReturnsGet(
  orderId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const invalid = validateUuid(orderId, "INVALID_ORDER_ID", "order");
  if (invalid) {
    return invalid;
  }
  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.GET("/api/v1/orders/{order_id}/returns", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { path: { order_id: orderId } },
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      return mapError(error, "RETURNS_UNAVAILABLE", "Unable to load return requests.");
    }
  });
}

export async function handleCustomerReturnPost(
  request: Request,
  orderId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const originErr = validateMutationOrigin(request);
  if (originErr) {
    return originErr;
  }
  const invalid = validateUuid(orderId, "INVALID_ORDER_ID", "order");
  if (invalid) {
    return invalid;
  }
  const body = await parseRequiredJsonBody<ReturnCreateRequest>(
    request,
    "Invalid return request payload.",
  );
  if (body instanceof Response) {
    return body;
  }
  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.POST("/api/v1/orders/{order_id}/returns", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { path: { order_id: orderId } },
          body,
        }),
      );
      return Response.json(data, { status: 201, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      return mapError(error, "RETURN_CREATE_FAILED", "Unable to submit return request.");
    }
  });
}

export async function handleCustomerReturnCancelPost(
  request: Request,
  returnId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const originErr = validateMutationOrigin(request);
  if (originErr) {
    return originErr;
  }
  const invalid = validateUuid(returnId, "INVALID_RETURN_ID", "return");
  if (invalid) {
    return invalid;
  }
  const parsed = await parseOptionalJsonObject(request, "Invalid return cancellation payload.");
  if (!parsed.ok) {
    return parsed.response;
  }
  const body = parsed.data as ReturnDecisionRequest;
  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.POST("/api/v1/returns/{return_id}/cancel", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { path: { return_id: returnId } },
          body,
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      return mapError(error, "RETURN_CANCEL_FAILED", "Unable to cancel return request.");
    }
  });
}

// ---------------------------------------------------------------------------
// Admin Operations BFF Handlers (STORE_MANAGER + ADMIN only)
// ---------------------------------------------------------------------------

export async function handleAdminRefundsLedgerGet(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const status = parseEnumParam<RefundStatus>(url.searchParams.get("status"), VALID_REFUND_STATUSES);
  const orderId = parseOptionalUuid(url.searchParams.get("order_id"));
  const q = url.searchParams.get("q")?.trim() || undefined;
  const limit = Math.min(100, Math.max(1, parseNonNegativeInt(url.searchParams.get("limit"), 20)));
  const offset = parseNonNegativeInt(url.searchParams.get("offset"), 0);

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/refunds", {
            headers: { Authorization: `Bearer ${accessToken}` },
            params: {
              query: {
                ...(status ? { status } : {}),
                ...(orderId ? { order_id: orderId } : {}),
                ...(q ? { q } : {}),
                limit,
                offset,
              },
            },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        return mapError(error, "ADMIN_REFUNDS_UNAVAILABLE", "Unable to load refund ledger.");
      }
    },
  );
}

export async function handleAdminOrderManualRefundPost(
  request: Request,
  orderId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const originErr = validateMutationOrigin(request);
  if (originErr) {
    return originErr;
  }
  const invalid = validateUuid(orderId, "INVALID_ORDER_ID", "order");
  if (invalid) {
    return invalid;
  }
  const body = await parseRequiredJsonBody<AdminManualRefundRequest>(
    request,
    "Invalid manual refund payload.",
  );
  if (body instanceof Response) {
    return body;
  }
  const forwarded = extractForwardedClientHeaders(request);
  const idempotencyKey = resolveIdempotencyKey(request);

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.POST("/api/v1/admin/orders/{order_id}/refunds", {
            headers: {
              Authorization: `Bearer ${accessToken}`,
              "Idempotency-Key": idempotencyKey,
              ...forwarded,
            },
            params: { path: { order_id: orderId } },
            body,
          }),
        );
        return Response.json(data, { status: 201, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        return mapError(error, "MANUAL_REFUND_FAILED", "Unable to issue manual refund.");
      }
    },
  );
}

export async function handleAdminRefundRequestsGet(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const status = parseEnumParam<RefundRequestStatus>(
    url.searchParams.get("status"),
    VALID_REFUND_REQUEST_STATUSES,
  );
  const rawReqReturn = url.searchParams.get("requires_return");
  const requiresReturn =
    rawReqReturn === "true" ? true : rawReqReturn === "false" ? false : undefined;
  const orderId = parseOptionalUuid(url.searchParams.get("order_id"));
  const q = url.searchParams.get("q")?.trim() || undefined;
  const limit = Math.min(100, Math.max(1, parseNonNegativeInt(url.searchParams.get("limit"), 20)));
  const offset = parseNonNegativeInt(url.searchParams.get("offset"), 0);

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/refund-requests", {
            headers: { Authorization: `Bearer ${accessToken}` },
            params: {
              query: {
                ...(status ? { status } : {}),
                ...(requiresReturn !== undefined ? { requires_return: requiresReturn } : {}),
                ...(orderId ? { order_id: orderId } : {}),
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
          "ADMIN_REFUND_REQUESTS_UNAVAILABLE",
          "Unable to load refund requests.",
        );
      }
    },
  );
}

export async function handleAdminRefundRequestDetailGet(
  requestId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const invalid = validateUuid(requestId, "INVALID_REQUEST_ID", "refund request");
  if (invalid) {
    return invalid;
  }
  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/refund-requests/{request_id}", {
            headers: { Authorization: `Bearer ${accessToken}` },
            params: { path: { request_id: requestId } },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        return mapError(
          error,
          "ADMIN_REFUND_REQUEST_UNAVAILABLE",
          "Unable to load refund request detail.",
        );
      }
    },
  );
}

export async function handleAdminRefundRequestReviewPost(
  request: Request,
  requestId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const originErr = validateMutationOrigin(request);
  if (originErr) {
    return originErr;
  }
  const invalid = validateUuid(requestId, "INVALID_REQUEST_ID", "refund request");
  if (invalid) {
    return invalid;
  }
  const parsed = await parseOptionalJsonObject(request, "Invalid review payload.");
  if (!parsed.ok) {
    return parsed.response;
  }
  const forwarded = extractForwardedClientHeaders(request);
  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.POST("/api/v1/admin/refund-requests/{request_id}/review", {
            headers: { Authorization: `Bearer ${accessToken}`, ...forwarded },
            params: { path: { request_id: requestId } },
            body: parsed.data as RefundRequestReviewRequest,
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        return mapError(error, "REFUND_REVIEW_FAILED", "Unable to review refund request.");
      }
    },
  );
}

export async function handleAdminRefundRequestApprovePost(
  request: Request,
  requestId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const originErr = validateMutationOrigin(request);
  if (originErr) {
    return originErr;
  }
  const invalid = validateUuid(requestId, "INVALID_REQUEST_ID", "refund request");
  if (invalid) {
    return invalid;
  }
  const parsed = await parseOptionalJsonObject(request, "Invalid approval payload.");
  if (!parsed.ok) {
    return parsed.response;
  }
  const forwarded = extractForwardedClientHeaders(request);
  const idempotencyKey = resolveIdempotencyKey(request);

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.POST("/api/v1/admin/refund-requests/{request_id}/approve", {
            headers: {
              Authorization: `Bearer ${accessToken}`,
              "Idempotency-Key": idempotencyKey,
              ...forwarded,
            },
            params: { path: { request_id: requestId } },
            body: parsed.data as RefundRequestApproveRequest,
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        return mapError(error, "REFUND_APPROVAL_FAILED", "Unable to approve refund request.");
      }
    },
  );
}

export async function handleAdminRefundRequestRetryPost(
  request: Request,
  requestId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const originErr = validateMutationOrigin(request);
  if (originErr) {
    return originErr;
  }
  const invalid = validateUuid(requestId, "INVALID_REQUEST_ID", "refund request");
  if (invalid) {
    return invalid;
  }
  const forwarded = extractForwardedClientHeaders(request);
  const idempotencyKey = resolveIdempotencyKey(request);

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.POST("/api/v1/admin/refund-requests/{request_id}/retry-refund", {
            headers: {
              Authorization: `Bearer ${accessToken}`,
              "Idempotency-Key": idempotencyKey,
              ...forwarded,
            },
            params: { path: { request_id: requestId } },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        return mapError(error, "REFUND_RETRY_FAILED", "Unable to retry refund payout.");
      }
    },
  );
}

export async function handleAdminRefundRequestRejectPost(
  request: Request,
  requestId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const originErr = validateMutationOrigin(request);
  if (originErr) {
    return originErr;
  }
  const invalid = validateUuid(requestId, "INVALID_REQUEST_ID", "refund request");
  if (invalid) {
    return invalid;
  }
  const parsed = await parseOptionalJsonObject(request, "Invalid rejection payload.");
  if (!parsed.ok) {
    return parsed.response;
  }
  const forwarded = extractForwardedClientHeaders(request);
  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.POST("/api/v1/admin/refund-requests/{request_id}/reject", {
            headers: { Authorization: `Bearer ${accessToken}`, ...forwarded },
            params: { path: { request_id: requestId } },
            body: parsed.data as RefundRequestDecisionRequest,
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        return mapError(error, "REFUND_REJECTION_FAILED", "Unable to reject refund request.");
      }
    },
  );
}

export async function handleAdminReturnsGet(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const status = parseEnumParam<ReturnStatus>(url.searchParams.get("status"), VALID_RETURN_STATUSES);
  const orderId = parseOptionalUuid(url.searchParams.get("order_id"));
  const q = url.searchParams.get("q")?.trim() || undefined;
  const limit = Math.min(100, Math.max(1, parseNonNegativeInt(url.searchParams.get("limit"), 20)));
  const offset = parseNonNegativeInt(url.searchParams.get("offset"), 0);

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/returns", {
            headers: { Authorization: `Bearer ${accessToken}` },
            params: {
              query: {
                ...(status ? { status } : {}),
                ...(orderId ? { order_id: orderId } : {}),
                ...(q ? { q } : {}),
                limit,
                offset,
              },
            },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        return mapError(error, "ADMIN_RETURNS_UNAVAILABLE", "Unable to load physical returns.");
      }
    },
  );
}

export async function handleAdminReturnDetailGet(
  returnId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const invalid = validateUuid(returnId, "INVALID_RETURN_ID", "return");
  if (invalid) {
    return invalid;
  }
  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/returns/{return_id}", {
            headers: { Authorization: `Bearer ${accessToken}` },
            params: { path: { return_id: returnId } },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        return mapError(error, "ADMIN_RETURN_UNAVAILABLE", "Unable to load return details.");
      }
    },
  );
}

export async function handleAdminOrderReturnPost(
  request: Request,
  orderId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const originErr = validateMutationOrigin(request);
  if (originErr) {
    return originErr;
  }
  const invalid = validateUuid(orderId, "INVALID_ORDER_ID", "order");
  if (invalid) {
    return invalid;
  }
  const body = await parseRequiredJsonBody<AdminReturnCreateRequest>(
    request,
    "Invalid return creation payload.",
  );
  if (body instanceof Response) {
    return body;
  }
  const forwarded = extractForwardedClientHeaders(request);

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.POST("/api/v1/admin/orders/{order_id}/returns", {
            headers: { Authorization: `Bearer ${accessToken}`, ...forwarded },
            params: { path: { order_id: orderId } },
            body,
          }),
        );
        return Response.json(data, { status: 201, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        return mapError(error, "ADMIN_RETURN_CREATE_FAILED", "Unable to create physical return.");
      }
    },
  );
}

export async function handleAdminReturnAuthorizePost(
  request: Request,
  returnId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const originErr = validateMutationOrigin(request);
  if (originErr) {
    return originErr;
  }
  const invalid = validateUuid(returnId, "INVALID_RETURN_ID", "return");
  if (invalid) {
    return invalid;
  }
  const parsed = await parseOptionalJsonObject(request, "Invalid return authorization payload.");
  if (!parsed.ok) {
    return parsed.response;
  }
  const forwarded = extractForwardedClientHeaders(request);
  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.POST("/api/v1/admin/returns/{return_id}/authorize", {
            headers: { Authorization: `Bearer ${accessToken}`, ...forwarded },
            params: { path: { return_id: returnId } },
            body: parsed.data as ReturnDecisionRequest,
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        return mapError(error, "RETURN_AUTHORIZE_FAILED", "Unable to authorize return.");
      }
    },
  );
}

export async function handleAdminReturnRejectPost(
  request: Request,
  returnId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const originErr = validateMutationOrigin(request);
  if (originErr) {
    return originErr;
  }
  const invalid = validateUuid(returnId, "INVALID_RETURN_ID", "return");
  if (invalid) {
    return invalid;
  }
  const parsed = await parseOptionalJsonObject(request, "Invalid return rejection payload.");
  if (!parsed.ok) {
    return parsed.response;
  }
  const forwarded = extractForwardedClientHeaders(request);
  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.POST("/api/v1/admin/returns/{return_id}/reject", {
            headers: { Authorization: `Bearer ${accessToken}`, ...forwarded },
            params: { path: { return_id: returnId } },
            body: parsed.data as ReturnDecisionRequest,
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        return mapError(error, "RETURN_REJECT_FAILED", "Unable to reject return.");
      }
    },
  );
}

export async function handleAdminReturnReceivePost(
  request: Request,
  returnId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const originErr = validateMutationOrigin(request);
  if (originErr) {
    return originErr;
  }
  const invalid = validateUuid(returnId, "INVALID_RETURN_ID", "return");
  if (invalid) {
    return invalid;
  }
  const body = await parseRequiredJsonBody<ReturnReceiveRequest>(
    request,
    "Invalid return receipt payload.",
  );
  if (body instanceof Response) {
    return body;
  }
  const forwarded = extractForwardedClientHeaders(request);
  const idempotencyKey = resolveIdempotencyKey(request);

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.POST("/api/v1/admin/returns/{return_id}/receive", {
            headers: {
              Authorization: `Bearer ${accessToken}`,
              "Idempotency-Key": idempotencyKey,
              ...forwarded,
            },
            params: { path: { return_id: returnId } },
            body,
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        return mapError(error, "RETURN_RECEIVE_FAILED", "Unable to receive returned goods.");
      }
    },
  );
}

export async function handleAdminReturnInspectPost(
  request: Request,
  returnId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const originErr = validateMutationOrigin(request);
  if (originErr) {
    return originErr;
  }
  const invalid = validateUuid(returnId, "INVALID_RETURN_ID", "return");
  if (invalid) {
    return invalid;
  }
  const body = await parseRequiredJsonBody<ReturnInspectRequest>(
    request,
    "Invalid return inspection payload.",
  );
  if (body instanceof Response) {
    return body;
  }
  const forwarded = extractForwardedClientHeaders(request);
  const idempotencyKey = resolveIdempotencyKey(request);

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.POST("/api/v1/admin/returns/{return_id}/inspect", {
            headers: {
              Authorization: `Bearer ${accessToken}`,
              "Idempotency-Key": idempotencyKey,
              ...forwarded,
            },
            params: { path: { return_id: returnId } },
            body,
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        return mapError(error, "RETURN_INSPECT_FAILED", "Unable to inspect returned goods.");
      }
    },
  );
}
