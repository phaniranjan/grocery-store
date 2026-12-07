import { unwrapApiResult } from "@/lib/api/client";
import { ApiClientError, toApiClientError } from "@/lib/api/errors";
import { withAdminSession, type BffHandlerDeps } from "@/lib/auth/bff-handlers";
import { extractForwardedClientHeaders, validateSameOriginRequest } from "@/lib/auth/csrf";
import { MANAGER_ROLES } from "@/lib/auth/roles";
import type {
  DraftPurchaseOrderFromLowStockRequest,
  GoodsReceiptCreateRequest,
  PurchaseOrderCancelRequest,
  PurchaseOrderCloseShortRequest,
  PurchaseOrderCreateRequest,
  PurchaseOrderStatus,
  PurchaseOrderUpdateRequest,
  SupplierCreateRequest,
  SupplierProductUpsertRequest,
  SupplierUpdateRequest,
} from "@/lib/purchasing/types";

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const VALID_PO_STATUSES: ReadonlySet<string> = new Set([
  "DRAFT",
  "SUBMITTED",
  "PARTIALLY_RECEIVED",
  "RECEIVED",
  "CANCELLED",
]);

function jsonBffError(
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

function mapApiClientError(error: ApiClientError): Response {
  const status = error.status === 0 ? 503 : error.status;
  return jsonBffError(
    status,
    error.code,
    error.status === 0 ? "Purchasing service is temporarily unavailable." : error.message,
    error.details ?? undefined,
  );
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

function validateMutationPreconditions(request: Request): Response | null {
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

export async function handleSuppliersListGet(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const q = url.searchParams.get("q")?.trim() || null;
  const activeOnly = url.searchParams.get("active_only") === "true";
  const limit = Math.min(100, Math.max(1, parseNonNegativeInt(url.searchParams.get("limit"), 50)));
  const offset = parseNonNegativeInt(url.searchParams.get("offset"), 0);

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/suppliers", {
            headers: { Authorization: `Bearer ${accessToken}` },
            params: {
              query: {
                q,
                active_only: activeOnly,
                limit,
                offset,
              },
            },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error);
        }
        return jsonBffError(503, "PURCHASING_SERVICE_UNAVAILABLE", "Unable to load suppliers.");
      }
    },
  );
}

export async function handleSupplierCreatePost(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const csrfErr = validateMutationPreconditions(request);
  if (csrfErr) {
    return csrfErr;
  }
  let body: SupplierCreateRequest;
  try {
    body = (await request.json()) as SupplierCreateRequest;
  } catch {
    return jsonBffError(400, "INVALID_REQUEST", "Invalid JSON supplier payload.");
  }
  const forwardedHeaders = extractForwardedClientHeaders(request, {
    trustProxyHeaders: deps.trustProxyHeaders,
    trustedProxyHosts: deps.trustedProxyHosts,
  });

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.POST("/api/v1/admin/suppliers", {
            headers: { ...forwardedHeaders, Authorization: `Bearer ${accessToken}` },
            body,
          }),
        );
        return Response.json(data, { status: 201, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error);
        }
        return jsonBffError(503, "PURCHASING_SERVICE_UNAVAILABLE", "Unable to create supplier.");
      }
    },
  );
}

export async function handleSupplierDetailGet(
  supplierId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const idErr = validateUuid(supplierId, "INVALID_SUPPLIER_ID", "supplier");
  if (idErr) {
    return idErr;
  }
  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/suppliers/{supplier_id}", {
            headers: { Authorization: `Bearer ${accessToken}` },
            params: { path: { supplier_id: supplierId } },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error);
        }
        return jsonBffError(503, "PURCHASING_SERVICE_UNAVAILABLE", "Unable to load supplier.");
      }
    },
  );
}

export async function handleSupplierUpdatePatch(
  request: Request,
  supplierId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const csrfErr = validateMutationPreconditions(request);
  if (csrfErr) {
    return csrfErr;
  }
  const idErr = validateUuid(supplierId, "INVALID_SUPPLIER_ID", "supplier");
  if (idErr) {
    return idErr;
  }
  let body: SupplierUpdateRequest;
  try {
    body = (await request.json()) as SupplierUpdateRequest;
  } catch {
    return jsonBffError(400, "INVALID_REQUEST", "Invalid JSON supplier update payload.");
  }
  const forwardedHeaders = extractForwardedClientHeaders(request, {
    trustProxyHeaders: deps.trustProxyHeaders,
    trustedProxyHosts: deps.trustedProxyHosts,
  });

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.PATCH("/api/v1/admin/suppliers/{supplier_id}", {
            headers: { ...forwardedHeaders, Authorization: `Bearer ${accessToken}` },
            params: { path: { supplier_id: supplierId } },
            body,
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error);
        }
        return jsonBffError(503, "PURCHASING_SERVICE_UNAVAILABLE", "Unable to update supplier.");
      }
    },
  );
}

export async function handleSupplierProductUpsertPut(
  request: Request,
  supplierId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const csrfErr = validateMutationPreconditions(request);
  if (csrfErr) {
    return csrfErr;
  }
  const idErr = validateUuid(supplierId, "INVALID_SUPPLIER_ID", "supplier");
  if (idErr) {
    return idErr;
  }
  let body: SupplierProductUpsertRequest;
  try {
    body = (await request.json()) as SupplierProductUpsertRequest;
  } catch {
    return jsonBffError(400, "INVALID_REQUEST", "Invalid JSON supplier-product payload.");
  }
  const forwardedHeaders = extractForwardedClientHeaders(request, {
    trustProxyHeaders: deps.trustProxyHeaders,
    trustedProxyHosts: deps.trustedProxyHosts,
  });

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.PUT("/api/v1/admin/suppliers/{supplier_id}/products", {
            headers: { ...forwardedHeaders, Authorization: `Bearer ${accessToken}` },
            params: { path: { supplier_id: supplierId } },
            body,
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error);
        }
        return jsonBffError(
          503,
          "PURCHASING_SERVICE_UNAVAILABLE",
          "Unable to save supplier product terms.",
        );
      }
    },
  );
}

export async function handleSupplierProductDelete(
  request: Request,
  supplierId: string,
  productId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const csrfErr = validateMutationPreconditions(request);
  if (csrfErr) {
    return csrfErr;
  }
  const supErr = validateUuid(supplierId, "INVALID_SUPPLIER_ID", "supplier");
  if (supErr) {
    return supErr;
  }
  const prodErr = validateUuid(productId, "INVALID_PRODUCT_ID", "product");
  if (prodErr) {
    return prodErr;
  }
  const forwardedHeaders = extractForwardedClientHeaders(request, {
    trustProxyHeaders: deps.trustProxyHeaders,
    trustedProxyHosts: deps.trustedProxyHosts,
  });

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.DELETE("/api/v1/admin/suppliers/{supplier_id}/products/{product_id}", {
            headers: { ...forwardedHeaders, Authorization: `Bearer ${accessToken}` },
            params: { path: { supplier_id: supplierId, product_id: productId } },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error);
        }
        return jsonBffError(
          503,
          "PURCHASING_SERVICE_UNAVAILABLE",
          "Unable to remove supplier product mapping.",
        );
      }
    },
  );
}

export async function handlePurchaseOrdersListGet(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const rawStatus = url.searchParams.get("status")?.trim().toUpperCase() || null;
  if (rawStatus && !VALID_PO_STATUSES.has(rawStatus)) {
    return jsonBffError(422, "INVALID_PO_STATUS", "Unsupported purchase order status filter.");
  }
  const rawSupplierId = url.searchParams.get("supplier_id")?.trim() || null;
  if (rawSupplierId) {
    const supErr = validateUuid(rawSupplierId, "INVALID_SUPPLIER_ID", "supplier");
    if (supErr) {
      return supErr;
    }
  }
  const q = url.searchParams.get("q")?.trim() || null;
  const limit = Math.min(100, Math.max(1, parseNonNegativeInt(url.searchParams.get("limit"), 25)));
  const offset = parseNonNegativeInt(url.searchParams.get("offset"), 0);

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/purchase-orders", {
            headers: { Authorization: `Bearer ${accessToken}` },
            params: {
              query: {
                status: (rawStatus as PurchaseOrderStatus | null) ?? null,
                supplier_id: rawSupplierId,
                q,
                limit,
                offset,
              },
            },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error);
        }
        return jsonBffError(
          503,
          "PURCHASING_SERVICE_UNAVAILABLE",
          "Unable to load purchase orders.",
        );
      }
    },
  );
}

export async function handlePurchaseOrderCreatePost(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const csrfErr = validateMutationPreconditions(request);
  if (csrfErr) {
    return csrfErr;
  }
  let body: PurchaseOrderCreateRequest;
  try {
    body = (await request.json()) as PurchaseOrderCreateRequest;
  } catch {
    return jsonBffError(400, "INVALID_REQUEST", "Invalid JSON purchase order payload.");
  }
  const forwardedHeaders = extractForwardedClientHeaders(request, {
    trustProxyHeaders: deps.trustProxyHeaders,
    trustedProxyHosts: deps.trustedProxyHosts,
  });

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.POST("/api/v1/admin/purchase-orders", {
            headers: { ...forwardedHeaders, Authorization: `Bearer ${accessToken}` },
            body,
          }),
        );
        return Response.json(data, { status: 201, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error);
        }
        return jsonBffError(
          503,
          "PURCHASING_SERVICE_UNAVAILABLE",
          "Unable to create purchase order.",
        );
      }
    },
  );
}

export async function handlePurchaseOrderDraftFromLowStockPost(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const csrfErr = validateMutationPreconditions(request);
  if (csrfErr) {
    return csrfErr;
  }
  let body: DraftPurchaseOrderFromLowStockRequest;
  try {
    body = (await request.json()) as DraftPurchaseOrderFromLowStockRequest;
  } catch {
    return jsonBffError(400, "INVALID_REQUEST", "Invalid JSON low-stock draft PO payload.");
  }
  const forwardedHeaders = extractForwardedClientHeaders(request, {
    trustProxyHeaders: deps.trustProxyHeaders,
    trustedProxyHosts: deps.trustedProxyHosts,
  });

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.POST("/api/v1/admin/purchase-orders/from-low-stock", {
            headers: { ...forwardedHeaders, Authorization: `Bearer ${accessToken}` },
            body,
          }),
        );
        return Response.json(data, { status: 201, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error);
        }
        return jsonBffError(
          503,
          "PURCHASING_SERVICE_UNAVAILABLE",
          "Unable to draft purchase order from low stock.",
        );
      }
    },
  );
}

export async function handlePurchaseOrderDetailGet(
  poId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const idErr = validateUuid(poId, "INVALID_PO_ID", "purchase order");
  if (idErr) {
    return idErr;
  }
  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/purchase-orders/{po_id}", {
            headers: { Authorization: `Bearer ${accessToken}` },
            params: { path: { po_id: poId } },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error);
        }
        return jsonBffError(
          503,
          "PURCHASING_SERVICE_UNAVAILABLE",
          "Unable to load purchase order details.",
        );
      }
    },
  );
}

export async function handlePurchaseOrderUpdatePatch(
  request: Request,
  poId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const csrfErr = validateMutationPreconditions(request);
  if (csrfErr) {
    return csrfErr;
  }
  const idErr = validateUuid(poId, "INVALID_PO_ID", "purchase order");
  if (idErr) {
    return idErr;
  }
  let body: PurchaseOrderUpdateRequest;
  try {
    body = (await request.json()) as PurchaseOrderUpdateRequest;
  } catch {
    return jsonBffError(400, "INVALID_REQUEST", "Invalid JSON purchase order update payload.");
  }
  const forwardedHeaders = extractForwardedClientHeaders(request, {
    trustProxyHeaders: deps.trustProxyHeaders,
    trustedProxyHosts: deps.trustedProxyHosts,
  });

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.PATCH("/api/v1/admin/purchase-orders/{po_id}", {
            headers: { ...forwardedHeaders, Authorization: `Bearer ${accessToken}` },
            params: { path: { po_id: poId } },
            body,
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error);
        }
        return jsonBffError(
          503,
          "PURCHASING_SERVICE_UNAVAILABLE",
          "Unable to update draft purchase order.",
        );
      }
    },
  );
}

export async function handlePurchaseOrderSubmitPost(
  request: Request,
  poId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const csrfErr = validateMutationPreconditions(request);
  if (csrfErr) {
    return csrfErr;
  }
  const idErr = validateUuid(poId, "INVALID_PO_ID", "purchase order");
  if (idErr) {
    return idErr;
  }
  const forwardedHeaders = extractForwardedClientHeaders(request, {
    trustProxyHeaders: deps.trustProxyHeaders,
    trustedProxyHosts: deps.trustedProxyHosts,
  });

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.POST("/api/v1/admin/purchase-orders/{po_id}/submit", {
            headers: { ...forwardedHeaders, Authorization: `Bearer ${accessToken}` },
            params: { path: { po_id: poId } },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error);
        }
        return jsonBffError(
          503,
          "PURCHASING_SERVICE_UNAVAILABLE",
          "Unable to submit purchase order.",
        );
      }
    },
  );
}

export async function handlePurchaseOrderCancelPost(
  request: Request,
  poId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const csrfErr = validateMutationPreconditions(request);
  if (csrfErr) {
    return csrfErr;
  }
  const idErr = validateUuid(poId, "INVALID_PO_ID", "purchase order");
  if (idErr) {
    return idErr;
  }
  let body: PurchaseOrderCancelRequest;
  try {
    body = (await request.json()) as PurchaseOrderCancelRequest;
  } catch {
    return jsonBffError(400, "INVALID_REQUEST", "Invalid JSON cancellation payload.");
  }
  const forwardedHeaders = extractForwardedClientHeaders(request, {
    trustProxyHeaders: deps.trustProxyHeaders,
    trustedProxyHosts: deps.trustedProxyHosts,
  });

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.POST("/api/v1/admin/purchase-orders/{po_id}/cancel", {
            headers: { ...forwardedHeaders, Authorization: `Bearer ${accessToken}` },
            params: { path: { po_id: poId } },
            body,
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error);
        }
        return jsonBffError(
          503,
          "PURCHASING_SERVICE_UNAVAILABLE",
          "Unable to cancel purchase order.",
        );
      }
    },
  );
}

export async function handlePurchaseOrderReceivePost(
  request: Request,
  poId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const csrfErr = validateMutationPreconditions(request);
  if (csrfErr) {
    return csrfErr;
  }
  const idErr = validateUuid(poId, "INVALID_PO_ID", "purchase order");
  if (idErr) {
    return idErr;
  }
  const idempotencyKey = request.headers.get("Idempotency-Key")?.trim();
  if (!idempotencyKey) {
    return jsonBffError(
      422,
      "MISSING_IDEMPOTENCY_KEY",
      "Idempotency-Key header is required when recording a goods receipt.",
    );
  }
  let body: GoodsReceiptCreateRequest;
  try {
    body = (await request.json()) as GoodsReceiptCreateRequest;
  } catch {
    return jsonBffError(400, "INVALID_REQUEST", "Invalid JSON goods receipt payload.");
  }
  const forwardedHeaders = extractForwardedClientHeaders(request, {
    trustProxyHeaders: deps.trustProxyHeaders,
    trustedProxyHosts: deps.trustedProxyHosts,
  });

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ accessToken, apiBaseUrl, fetchImpl }) => {
      let backendResponse: Response;
      try {
        backendResponse = await fetchImpl(
          `${apiBaseUrl}/api/v1/admin/purchase-orders/${poId}/receive`,
          {
            method: "POST",
            headers: {
              ...forwardedHeaders,
              Authorization: `Bearer ${accessToken}`,
              "Content-Type": "application/json",
              "Idempotency-Key": idempotencyKey,
            },
            body: JSON.stringify(body),
          },
        );
      } catch (cause) {
        return mapApiClientError(toApiClientError({ status: 0, cause }));
      }

      if (!backendResponse.ok) {
        let errorBody: unknown = null;
        try {
          errorBody = await backendResponse.json();
        } catch {
          errorBody = null;
        }
        return mapApiClientError(
          toApiClientError({
            status: backendResponse.status,
            errorBody,
            responseHeaders: backendResponse.headers,
          }),
        );
      }

      const data = (await backendResponse.json()) as unknown;
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    },
  );
}

export async function handlePurchaseOrderCloseShortPost(
  request: Request,
  poId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const csrfErr = validateMutationPreconditions(request);
  if (csrfErr) {
    return csrfErr;
  }
  const idErr = validateUuid(poId, "INVALID_PO_ID", "purchase order");
  if (idErr) {
    return idErr;
  }
  let body: PurchaseOrderCloseShortRequest;
  try {
    body = (await request.json()) as PurchaseOrderCloseShortRequest;
  } catch {
    return jsonBffError(400, "INVALID_REQUEST", "Invalid JSON short-closure payload.");
  }
  const forwardedHeaders = extractForwardedClientHeaders(request, {
    trustProxyHeaders: deps.trustProxyHeaders,
    trustedProxyHosts: deps.trustedProxyHosts,
  });

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.POST("/api/v1/admin/purchase-orders/{po_id}/close-short", {
            headers: { ...forwardedHeaders, Authorization: `Bearer ${accessToken}` },
            params: { path: { po_id: poId } },
            body,
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error);
        }
        return jsonBffError(
          503,
          "PURCHASING_SERVICE_UNAVAILABLE",
          "Unable to close purchase order short.",
        );
      }
    },
  );
}
