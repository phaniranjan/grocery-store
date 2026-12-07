import { unwrapApiResult } from "@/lib/api/client";
import { ApiClientError, toApiClientError } from "@/lib/api/errors";
import type { components } from "@/lib/api/generated/schema";
import { withAdminSession, type BffHandlerDeps } from "@/lib/auth/bff-handlers";
import { extractForwardedClientHeaders, validateSameOriginRequest } from "@/lib/auth/csrf";
import { MANAGER_ROLES, PICKER_ROLES } from "@/lib/auth/roles";
import type { InventoryAdjustmentRequest, InventoryMovementReason } from "@/lib/inventory/types";

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const MAX_CSV_UPLOAD_BYTES = 2 * 1024 * 1024;
const VALID_MOVEMENT_REASONS: ReadonlySet<string> = new Set([
  "RESTOCK",
  "STOCK_TAKE",
  "ORDER_COMMIT",
  "ORDER_CANCEL",
  "DAMAGE",
  "EXPIRY",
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
    error.status === 0 ? "Inventory service is temporarily unavailable." : error.message,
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

export async function handleInventoryListGet(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const q = url.searchParams.get("q")?.trim() || undefined;
  const lowStockOnly = url.searchParams.get("low_stock_only") === "true";
  const outOfStockOnly = url.searchParams.get("out_of_stock_only") === "true";
  const limit = Math.min(100, Math.max(1, parseNonNegativeInt(url.searchParams.get("limit"), 20)));
  const offset = parseNonNegativeInt(url.searchParams.get("offset"), 0);

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: PICKER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/inventory", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: {
            query: {
              q: q ?? null,
              low_stock_only: lowStockOnly,
              out_of_stock_only: outOfStockOnly,
              limit,
              offset,
            },
          },
        }),
      );
      return Response.json(data, {
        status: 200,
        headers: { "Cache-Control": "no-store" },
      });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapApiClientError(error);
      }
      return jsonBffError(503, "INVENTORY_SERVICE_UNAVAILABLE", "Unable to load inventory.");
    }
  });
}

export async function handleInventoryExportGet(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const q = url.searchParams.get("q")?.trim() || undefined;
  const lowStockOnly = url.searchParams.get("low_stock_only") === "true";
  const outOfStockOnly = url.searchParams.get("out_of_stock_only") === "true";

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ accessToken, apiBaseUrl, fetchImpl }) => {
      const params = new URLSearchParams();
      if (q) {
        params.set("q", q);
      }
      if (lowStockOnly) {
        params.set("low_stock_only", "true");
      }
      if (outOfStockOnly) {
        params.set("out_of_stock_only", "true");
      }
      const querySuffix = params.toString();
      const targetUrl = `${apiBaseUrl}/api/v1/admin/inventory/export${querySuffix ? `?${querySuffix}` : ""}`;

      let backendResponse: Response;
      try {
        backendResponse = await fetchImpl(targetUrl, {
          method: "GET",
          headers: { Authorization: `Bearer ${accessToken}` },
        });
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

      const csvBody = await backendResponse.text();
      return new Response(csvBody, {
        status: 200,
        headers: {
          "Content-Type": "text/csv; charset=utf-8",
          "Content-Disposition": 'attachment; filename="inventory-stock-take.csv"',
          "Cache-Control": "no-store",
        },
      });
    },
  );
}

export async function handleInventoryAdjustPost(
  request: Request,
  productId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  if (!UUID_PATTERN.test(productId)) {
    return jsonBffError(400, "INVALID_PRODUCT_ID", "Invalid product identifier.");
  }

  let body: InventoryAdjustmentRequest;
  try {
    body = (await request.json()) as InventoryAdjustmentRequest;
  } catch {
    return jsonBffError(400, "INVALID_REQUEST", "Invalid JSON adjustment payload.");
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
          client.POST("/api/v1/admin/inventory/{product_id}/adjust", {
            headers: { ...forwardedHeaders, Authorization: `Bearer ${accessToken}` },
            params: { path: { product_id: productId } },
            body,
          }),
        );
      return Response.json(data, {
        status: 200,
        headers: { "Cache-Control": "no-store" },
      });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapApiClientError(error);
      }
      return jsonBffError(503, "INVENTORY_SERVICE_UNAVAILABLE", "Unable to adjust inventory.");
    }
  });
}

export async function handleInventoryMovementsGet(
  request: Request,
  productId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!UUID_PATTERN.test(productId)) {
    return jsonBffError(400, "INVALID_PRODUCT_ID", "Invalid product identifier.");
  }

  const url = new URL(request.url);
  const rawReason = url.searchParams.get("reason")?.trim().toUpperCase() || null;
  if (rawReason && !VALID_MOVEMENT_REASONS.has(rawReason)) {
    return jsonBffError(422, "INVALID_MOVEMENT_REASON", "Unsupported movement reason filter.");
  }
  const reason = rawReason as InventoryMovementReason | null;
  const limit = Math.min(100, Math.max(1, parseNonNegativeInt(url.searchParams.get("limit"), 20)));
  const offset = parseNonNegativeInt(url.searchParams.get("offset"), 0);

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/inventory/{product_id}/movements", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: {
            path: { product_id: productId },
            query: {
              reason,
              limit,
              offset,
            },
          },
        }),
      );
      return Response.json(data, {
        status: 200,
        headers: { "Cache-Control": "no-store" },
      });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapApiClientError(error);
      }
      return jsonBffError(503, "INVENTORY_SERVICE_UNAVAILABLE", "Unable to load movements.");
    }
  });
}

export async function handleInventoryBulkImportPost(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  let incomingForm: FormData;
  try {
    incomingForm = await request.formData();
  } catch {
    return jsonBffError(400, "INVALID_REQUEST", "Multipart form upload is required.");
  }

  const uploadedFile = incomingForm.get("file");
  if (!(uploadedFile instanceof Blob)) {
    return jsonBffError(400, "MISSING_CSV_FILE", "Please attach a CSV file to upload.");
  }
  if (uploadedFile.size === 0) {
    return jsonBffError(422, "EMPTY_CSV", "CSV file must not be empty.");
  }
  if (uploadedFile.size > MAX_CSV_UPLOAD_BYTES) {
    return jsonBffError(422, "CSV_TOO_LARGE", "CSV file exceeds the 2 MiB maximum upload limit.");
  }

  const fileBytes =
    typeof uploadedFile.arrayBuffer === "function"
      ? await uploadedFile.arrayBuffer()
      : await new Response(uploadedFile).arrayBuffer();
  const fileName =
    "name" in uploadedFile && typeof uploadedFile.name === "string" && uploadedFile.name
      ? uploadedFile.name
      : "stock-take.csv";
  const fileType = uploadedFile.type || "text/csv";

  const forwardedHeaders = extractForwardedClientHeaders(request, {
    trustProxyHeaders: deps.trustProxyHeaders,
    trustedProxyHosts: deps.trustedProxyHosts,
  });

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ accessToken, apiBaseUrl, fetchImpl }) => {
    const outgoing = new FormData();
    outgoing.append("file", new Blob([fileBytes], { type: fileType }), fileName);

    let backendResponse: Response;
    try {
      backendResponse = await fetchImpl(`${apiBaseUrl}/api/v1/admin/inventory/bulk-import`, {
        method: "POST",
        headers: {
          ...forwardedHeaders,
          Authorization: `Bearer ${accessToken}`,
        },
        body: outgoing,
      });
    } catch (cause) {
      return mapApiClientError(toApiClientError({ status: 0, cause }));
    }

    let payload: unknown = null;
    try {
      payload = await backendResponse.json();
    } catch {
      payload = null;
    }

    if (!backendResponse.ok) {
      return mapApiClientError(
        toApiClientError({
          status: backendResponse.status,
          errorBody: payload,
          responseHeaders: backendResponse.headers,
        }),
      );
    }

    return Response.json(payload as components["schemas"]["BulkInventoryImportResponse"], {
      status: 200,
      headers: { "Cache-Control": "no-store" },
    });
  });
}
