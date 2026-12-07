import { unwrapApiResult } from "@/lib/api/client";
import { ApiClientError } from "@/lib/api/errors";
import { withAdminSession, type BffHandlerDeps } from "@/lib/auth/bff-handlers";
import { extractForwardedClientHeaders, validateSameOriginRequest } from "@/lib/auth/csrf";
import { MANAGER_ROLES, PICKER_ROLES } from "@/lib/auth/roles";
import type {
  AdminOrderStatusTransitionRequest,
  CollectionFulfilmentStatus,
  CollectionHandoverRequest,
  CollectionReadyRequest,
  DeliveryCompleteRequest,
  DeliveryDispatchRequest,
  DeliveryFulfilmentStatus,
  FulfilmentType,
  OrderItemPickRequest,
  OrderItemSubstituteRequest,
  OrderStatus,
  SlotCreateRequest,
  SlotGenerateRequest,
  SlotUpdateRequest,
} from "@/lib/ops/types";

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const VALID_ORDER_STATUSES: ReadonlySet<string> = new Set<OrderStatus>([
  "PENDING_PAYMENT",
  "CONFIRMED",
  "PICKING",
  "PACKED",
  "OUT_FOR_DELIVERY",
  "DELIVERED",
  "READY_FOR_COLLECTION",
  "COLLECTED",
  "PARTIALLY_REFUNDED",
  "CANCELLED",
]);

const VALID_FULFILMENT_TYPES: ReadonlySet<string> = new Set<FulfilmentType>([
  "DELIVERY",
  "COLLECTION",
]);

const VALID_DELIVERY_STATUSES: ReadonlySet<string> = new Set<DeliveryFulfilmentStatus>([
  "PENDING",
  "OUT_FOR_DELIVERY",
  "DELIVERED",
  "FAILED",
]);

const VALID_COLLECTION_STATUSES: ReadonlySet<string> = new Set<CollectionFulfilmentStatus>([
  "STAGING",
  "READY",
  "COLLECTED",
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

function mapApiClientError(error: ApiClientError, unavailableMessage: string): Response {
  const status = error.status === 0 ? 503 : error.status;
  return jsonBffError(
    status,
    error.code,
    error.status === 0 ? unavailableMessage : error.message,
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
  if (!trimmed) {
    return undefined;
  }
  return trimmed;
}

function redactAdminOrderDetail(data: unknown): unknown {
  if (typeof data !== "object" || data === null) {
    return data;
  }
  const record = data as Record<string, unknown>;
  const cf = record.collection_fulfilment;
  if (typeof cf === "object" && cf !== null && "pickup_code" in cf) {
    const { pickup_code: _omitted, ...safeCollection } = cf as Record<string, unknown>;
    void _omitted;
    return { ...record, collection_fulfilment: safeCollection };
  }
  return data;
}

function redactCollectionsQueue(data: unknown): unknown {
  if (typeof data !== "object" || data === null) {
    return data;
  }
  const record = data as Record<string, unknown>;
  if (!Array.isArray(record.items)) {
    return data;
  }
  return {
    ...record,
    items: record.items.map((item) => {
      if (typeof item === "object" && item !== null && "pickup_code" in item) {
        const { pickup_code: _omitted, ...safeItem } = item as Record<string, unknown>;
        void _omitted;
        return safeItem;
      }
      return item;
    }),
  };
}

async function parseJsonObject(request: Request): Promise<Record<string, unknown> | null> {
  try {
    const parsed: unknown = await request.json();
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
      return null;
    }
    return parsed as Record<string, unknown>;
  } catch {
    return null;
  }
}

export async function handleAdminOrdersListGet(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const statusParam = url.searchParams.get("status")?.trim() || null;
  if (statusParam && !VALID_ORDER_STATUSES.has(statusParam)) {
    return jsonBffError(400, "INVALID_ORDER_STATUS", "Order status filter is invalid.");
  }
  const fulfilmentParam = url.searchParams.get("fulfilment_type")?.trim() || null;
  if (fulfilmentParam && !VALID_FULFILMENT_TYPES.has(fulfilmentParam)) {
    return jsonBffError(400, "INVALID_FULFILMENT_TYPE", "Fulfilment type filter is invalid.");
  }
  const slotId = parseOptionalUuid(url.searchParams.get("slot_id"));
  if (slotId && !UUID_PATTERN.test(slotId)) {
    return jsonBffError(400, "INVALID_SLOT_ID", "Slot ID filter must be a valid UUID.");
  }
  const q = url.searchParams.get("q")?.trim() || undefined;
  const limit = Math.min(100, Math.max(1, parseNonNegativeInt(url.searchParams.get("limit"), 20)));
  const offset = parseNonNegativeInt(url.searchParams.get("offset"), 0);

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: PICKER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/orders", {
            headers: { Authorization: `Bearer ${accessToken}` },
            params: {
              query: {
                status: parseEnumParam<OrderStatus>(statusParam, VALID_ORDER_STATUSES) ?? null,
                slot_id: slotId ?? null,
                fulfilment_type:
                  parseEnumParam<FulfilmentType>(fulfilmentParam, VALID_FULFILMENT_TYPES) ?? null,
                q: q ?? null,
                limit,
                offset,
              },
            },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error, "Orders service is temporarily unavailable.");
        }
        return jsonBffError(503, "ORDERS_SERVICE_UNAVAILABLE", "Unable to load orders.");
      }
    },
  );
}

export async function handleAdminOrderDetailGet(
  orderId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!UUID_PATTERN.test(orderId)) {
    return jsonBffError(400, "INVALID_ORDER_ID", "Order ID must be a valid UUID.");
  }

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: PICKER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/orders/{order_id}", {
            headers: { Authorization: `Bearer ${accessToken}` },
            params: { path: { order_id: orderId } },
          }),
        );
        return Response.json(redactAdminOrderDetail(data), {
          status: 200,
          headers: { "Cache-Control": "no-store" },
        });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error, "Orders service is temporarily unavailable.");
        }
        return jsonBffError(503, "ORDERS_SERVICE_UNAVAILABLE", "Unable to load order details.");
      }
    },
  );
}

export async function handleAdminOrderStatusPatch(
  request: Request,
  orderId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not permitted.");
  }
  if (!UUID_PATTERN.test(orderId)) {
    return jsonBffError(400, "INVALID_ORDER_ID", "Order ID must be a valid UUID.");
  }
  const body = await parseJsonObject(request);
  if (!body) {
    return jsonBffError(400, "INVALID_JSON", "Request body must be valid JSON.");
  }
  const toStatus = typeof body.to_status === "string" ? body.to_status.trim() : "";
  if (!VALID_ORDER_STATUSES.has(toStatus)) {
    return jsonBffError(422, "VALIDATION_ERROR", "Target order status is invalid.");
  }
  const reason = typeof body.reason === "string" ? body.reason.trim() || null : null;

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: PICKER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const payload: AdminOrderStatusTransitionRequest = {
          to_status: toStatus as OrderStatus,
          ...(reason !== null ? { reason } : {}),
        };
        const data = await unwrapApiResult(
          client.PATCH("/api/v1/admin/orders/{order_id}/status", {
            headers: {
              Authorization: `Bearer ${accessToken}`,
              ...extractForwardedClientHeaders(request, {
                trustProxyHeaders: deps.trustProxyHeaders,
                trustedProxyHosts: deps.trustedProxyHosts,
              }),
            },
            params: { path: { order_id: orderId } },
            body: payload,
          }),
        );
        return Response.json(redactAdminOrderDetail(data), {
          status: 200,
          headers: { "Cache-Control": "no-store" },
        });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error, "Orders service is temporarily unavailable.");
        }
        return jsonBffError(
          503,
          "ORDERS_SERVICE_UNAVAILABLE",
          "Unable to update order status.",
        );
      }
    },
  );
}

export async function handleAdminOrderItemPickPost(
  request: Request,
  orderId: string,
  itemId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not permitted.");
  }
  if (!UUID_PATTERN.test(orderId)) {
    return jsonBffError(400, "INVALID_ORDER_ID", "Order ID must be a valid UUID.");
  }
  if (!UUID_PATTERN.test(itemId)) {
    return jsonBffError(400, "INVALID_ITEM_ID", "Order item ID must be a valid UUID.");
  }
  const body = await parseJsonObject(request);
  if (!body) {
    return jsonBffError(400, "INVALID_JSON", "Request body must be valid JSON.");
  }
  const action = typeof body.action === "string" ? body.action.trim() : "";
  if (action !== "PICKED" && action !== "OUT_OF_STOCK") {
    return jsonBffError(422, "VALIDATION_ERROR", "Pick action must be PICKED or OUT_OF_STOCK.");
  }

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: PICKER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const payload: OrderItemPickRequest = {
          action,
          ...(body.picked_qty !== undefined && body.picked_qty !== null && body.picked_qty !== ""
            ? { picked_qty: body.picked_qty as number | string }
            : {}),
          ...(body.actual_weight_grams !== undefined &&
          body.actual_weight_grams !== null &&
          body.actual_weight_grams !== ""
            ? { actual_weight_grams: Number(body.actual_weight_grams) }
            : {}),
        };
        const data = await unwrapApiResult(
          client.POST("/api/v1/admin/orders/{order_id}/items/{item_id}/pick", {
            headers: {
              Authorization: `Bearer ${accessToken}`,
              ...extractForwardedClientHeaders(request, {
                trustProxyHeaders: deps.trustProxyHeaders,
                trustedProxyHosts: deps.trustedProxyHosts,
              }),
            },
            params: { path: { order_id: orderId, item_id: itemId } },
            body: payload,
          }),
        );
        return Response.json(redactAdminOrderDetail(data), {
          status: 200,
          headers: { "Cache-Control": "no-store" },
        });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error, "Orders service is temporarily unavailable.");
        }
        return jsonBffError(503, "ORDERS_SERVICE_UNAVAILABLE", "Unable to record item pick.");
      }
    },
  );
}

export async function handleAdminOrderItemSubstitutePost(
  request: Request,
  orderId: string,
  itemId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not permitted.");
  }
  if (!UUID_PATTERN.test(orderId)) {
    return jsonBffError(400, "INVALID_ORDER_ID", "Order ID must be a valid UUID.");
  }
  if (!UUID_PATTERN.test(itemId)) {
    return jsonBffError(400, "INVALID_ITEM_ID", "Order item ID must be a valid UUID.");
  }
  const body = await parseJsonObject(request);
  if (!body) {
    return jsonBffError(400, "INVALID_JSON", "Request body must be valid JSON.");
  }
  const substituteProductId =
    typeof body.substitute_product_id === "string" ? body.substitute_product_id.trim() : "";
  if (!UUID_PATTERN.test(substituteProductId)) {
    return jsonBffError(
      422,
      "VALIDATION_ERROR",
      "substitute_product_id must be a valid UUID.",
    );
  }

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: PICKER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const rawSubQty = body.substitute_qty ?? body.substituted_qty;
        const payload: OrderItemSubstituteRequest = {
          substitute_product_id: substituteProductId,
          ...(rawSubQty !== undefined && rawSubQty !== null && rawSubQty !== ""
            ? { substitute_qty: rawSubQty as number | string }
            : {}),
          ...(typeof body.reason === "string" && body.reason.trim()
            ? { reason: body.reason.trim() }
            : {}),
        };
        const data = await unwrapApiResult(
          client.POST("/api/v1/admin/orders/{order_id}/items/{item_id}/substitute", {
            headers: {
              Authorization: `Bearer ${accessToken}`,
              ...extractForwardedClientHeaders(request, {
                trustProxyHeaders: deps.trustProxyHeaders,
                trustedProxyHosts: deps.trustedProxyHosts,
              }),
            },
            params: { path: { order_id: orderId, item_id: itemId } },
            body: payload,
          }),
        );
        return Response.json(redactAdminOrderDetail(data), {
          status: 200,
          headers: { "Cache-Control": "no-store" },
        });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error, "Orders service is temporarily unavailable.");
        }
        return jsonBffError(
          503,
          "ORDERS_SERVICE_UNAVAILABLE",
          "Unable to apply item substitution.",
        );
      }
    },
  );
}

export async function handleDeliveryManifestGet(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const slotId = parseOptionalUuid(url.searchParams.get("slot_id"));
  if (slotId && !UUID_PATTERN.test(slotId)) {
    return jsonBffError(400, "INVALID_SLOT_ID", "Slot ID filter must be a valid UUID.");
  }
  const deliveryStatusRaw = url.searchParams.get("delivery_status")?.trim() || null;
  if (deliveryStatusRaw && !VALID_DELIVERY_STATUSES.has(deliveryStatusRaw)) {
    return jsonBffError(400, "INVALID_DELIVERY_STATUS", "Delivery status filter is invalid.");
  }
  const orderStatusRaw = url.searchParams.get("order_status")?.trim() || null;
  if (orderStatusRaw && !VALID_ORDER_STATUSES.has(orderStatusRaw)) {
    return jsonBffError(400, "INVALID_ORDER_STATUS", "Order status filter is invalid.");
  }
  const limit = Math.min(100, Math.max(1, parseNonNegativeInt(url.searchParams.get("limit"), 25)));
  const offset = parseNonNegativeInt(url.searchParams.get("offset"), 0);

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: PICKER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/deliveries/manifest", {
            headers: { Authorization: `Bearer ${accessToken}` },
            params: {
              query: {
                slot_id: slotId ?? null,
                delivery_status:
                  parseEnumParam<DeliveryFulfilmentStatus>(
                    deliveryStatusRaw,
                    VALID_DELIVERY_STATUSES,
                  ) ?? null,
                order_status:
                  parseEnumParam<OrderStatus>(orderStatusRaw, VALID_ORDER_STATUSES) ?? null,
                limit,
                offset,
              },
            },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error, "Delivery manifest service is temporarily unavailable.");
        }
        return jsonBffError(
          503,
          "FULFILMENT_SERVICE_UNAVAILABLE",
          "Unable to load delivery manifest.",
        );
      }
    },
  );
}

export async function handleDeliveryDispatchPatch(
  request: Request,
  orderId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not permitted.");
  }
  if (!UUID_PATTERN.test(orderId)) {
    return jsonBffError(400, "INVALID_ORDER_ID", "Order ID must be a valid UUID.");
  }
  const body = await parseJsonObject(request);
  if (!body) {
    return jsonBffError(400, "INVALID_JSON", "Request body must be valid JSON.");
  }
  const driverName = typeof body.driver_name === "string" ? body.driver_name.trim() : "";
  if (!driverName) {
    return jsonBffError(422, "VALIDATION_ERROR", "Driver name is required.");
  }

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: PICKER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const payload: DeliveryDispatchRequest = {
          driver_name: driverName,
          ...(typeof body.note === "string" && body.note.trim() ? { note: body.note.trim() } : {}),
        };
        const data = await unwrapApiResult(
          client.PATCH("/api/v1/admin/deliveries/{order_id}/dispatch", {
            headers: {
              Authorization: `Bearer ${accessToken}`,
              ...extractForwardedClientHeaders(request, {
                trustProxyHeaders: deps.trustProxyHeaders,
                trustedProxyHosts: deps.trustedProxyHosts,
              }),
            },
            params: { path: { order_id: orderId } },
            body: payload,
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error, "Delivery dispatch service is temporarily unavailable.");
        }
        return jsonBffError(503, "FULFILMENT_SERVICE_UNAVAILABLE", "Unable to dispatch order.");
      }
    },
  );
}

export async function handleDeliveryCompletePatch(
  request: Request,
  orderId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not permitted.");
  }
  if (!UUID_PATTERN.test(orderId)) {
    return jsonBffError(400, "INVALID_ORDER_ID", "Order ID must be a valid UUID.");
  }
  const body = await parseJsonObject(request);
  if (!body) {
    return jsonBffError(400, "INVALID_JSON", "Request body must be valid JSON.");
  }
  const outcome = typeof body.outcome === "string" ? body.outcome.trim() : "";
  if (outcome !== "DELIVERED" && outcome !== "FAILED") {
    return jsonBffError(422, "VALIDATION_ERROR", "Outcome must be DELIVERED or FAILED.");
  }

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: PICKER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const payload: DeliveryCompleteRequest = {
          outcome,
          ...(typeof body.reason === "string" && body.reason.trim()
            ? { reason: body.reason.trim() }
            : {}),
        };
        const data = await unwrapApiResult(
          client.PATCH("/api/v1/admin/deliveries/{order_id}/complete", {
            headers: {
              Authorization: `Bearer ${accessToken}`,
              ...extractForwardedClientHeaders(request, {
                trustProxyHeaders: deps.trustProxyHeaders,
                trustedProxyHosts: deps.trustedProxyHosts,
              }),
            },
            params: { path: { order_id: orderId } },
            body: payload,
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(
            error,
            "Delivery completion service is temporarily unavailable.",
          );
        }
        return jsonBffError(
          503,
          "FULFILMENT_SERVICE_UNAVAILABLE",
          "Unable to record delivery completion.",
        );
      }
    },
  );
}

export async function handleCollectionsQueueGet(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const slotId = parseOptionalUuid(url.searchParams.get("slot_id"));
  if (slotId && !UUID_PATTERN.test(slotId)) {
    return jsonBffError(400, "INVALID_SLOT_ID", "Slot ID filter must be a valid UUID.");
  }
  const collectionStatusRaw = url.searchParams.get("collection_status")?.trim() || null;
  if (collectionStatusRaw && !VALID_COLLECTION_STATUSES.has(collectionStatusRaw)) {
    return jsonBffError(400, "INVALID_COLLECTION_STATUS", "Collection status filter is invalid.");
  }
  const orderStatusRaw = url.searchParams.get("order_status")?.trim() || null;
  if (orderStatusRaw && !VALID_ORDER_STATUSES.has(orderStatusRaw)) {
    return jsonBffError(400, "INVALID_ORDER_STATUS", "Order status filter is invalid.");
  }
  const pickupCode = url.searchParams.get("pickup_code")?.trim() || undefined;
  const limit = Math.min(100, Math.max(1, parseNonNegativeInt(url.searchParams.get("limit"), 25)));
  const offset = parseNonNegativeInt(url.searchParams.get("offset"), 0);

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: PICKER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/collections", {
            headers: { Authorization: `Bearer ${accessToken}` },
            params: {
              query: {
                slot_id: slotId ?? null,
                collection_status:
                  parseEnumParam<CollectionFulfilmentStatus>(
                    collectionStatusRaw,
                    VALID_COLLECTION_STATUSES,
                  ) ?? null,
                order_status:
                  parseEnumParam<OrderStatus>(orderStatusRaw, VALID_ORDER_STATUSES) ?? null,
                pickup_code: pickupCode ?? null,
                limit,
                offset,
              },
            },
          }),
        );
        return Response.json(redactCollectionsQueue(data), {
          status: 200,
          headers: { "Cache-Control": "no-store" },
        });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error, "Collections service is temporarily unavailable.");
        }
        return jsonBffError(
          503,
          "FULFILMENT_SERVICE_UNAVAILABLE",
          "Unable to load Click & Collect queue.",
        );
      }
    },
  );
}

export async function handleCollectionReadyPatch(
  request: Request,
  orderId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not permitted.");
  }
  if (!UUID_PATTERN.test(orderId)) {
    return jsonBffError(400, "INVALID_ORDER_ID", "Order ID must be a valid UUID.");
  }
  const body = await parseJsonObject(request);
  if (!body) {
    return jsonBffError(400, "INVALID_JSON", "Request body must be valid JSON.");
  }
  const stagingZone = typeof body.staging_zone === "string" ? body.staging_zone.trim() : "";
  if (!stagingZone) {
    return jsonBffError(422, "VALIDATION_ERROR", "Staging zone is required.");
  }

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: PICKER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const payload: CollectionReadyRequest = {
          staging_zone: stagingZone,
          ...(typeof body.note === "string" && body.note.trim() ? { note: body.note.trim() } : {}),
        };
        const data = await unwrapApiResult(
          client.PATCH("/api/v1/admin/collections/{order_id}/ready", {
            headers: {
              Authorization: `Bearer ${accessToken}`,
              ...extractForwardedClientHeaders(request, {
                trustProxyHeaders: deps.trustProxyHeaders,
                trustedProxyHosts: deps.trustedProxyHosts,
              }),
            },
            params: { path: { order_id: orderId } },
            body: payload,
          }),
        );
        return Response.json(redactAdminOrderDetail(data), {
          status: 200,
          headers: { "Cache-Control": "no-store" },
        });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error, "Collections service is temporarily unavailable.");
        }
        return jsonBffError(
          503,
          "FULFILMENT_SERVICE_UNAVAILABLE",
          "Unable to mark collection order ready.",
        );
      }
    },
  );
}

export async function handleCollectionCollectPost(
  request: Request,
  orderId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not permitted.");
  }
  if (!UUID_PATTERN.test(orderId)) {
    return jsonBffError(400, "INVALID_ORDER_ID", "Order ID must be a valid UUID.");
  }
  const body = await parseJsonObject(request);
  if (!body) {
    return jsonBffError(400, "INVALID_JSON", "Request body must be valid JSON.");
  }
  const pickupCode = typeof body.pickup_code === "string" ? body.pickup_code.trim() : "";
  if (pickupCode.length < 4 || pickupCode.length > 16) {
    return jsonBffError(
      422,
      "VALIDATION_ERROR",
      "Pickup code must be between 4 and 16 characters.",
    );
  }

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: PICKER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const payload: CollectionHandoverRequest = {
          pickup_code: pickupCode,
          ...(typeof body.note === "string" && body.note.trim() ? { note: body.note.trim() } : {}),
        };
        const data = await unwrapApiResult(
          client.POST("/api/v1/admin/collections/{order_id}/collect", {
            headers: {
              Authorization: `Bearer ${accessToken}`,
              ...extractForwardedClientHeaders(request, {
                trustProxyHeaders: deps.trustProxyHeaders,
                trustedProxyHosts: deps.trustedProxyHosts,
              }),
            },
            params: { path: { order_id: orderId } },
            body: payload,
          }),
        );
        return Response.json(redactAdminOrderDetail(data), {
          status: 200,
          headers: { "Cache-Control": "no-store" },
        });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error, "Collections service is temporarily unavailable.");
        }
        return jsonBffError(
          503,
          "FULFILMENT_SERVICE_UNAVAILABLE",
          "Unable to complete collection handover.",
        );
      }
    },
  );
}

export async function handleAdminSlotsListGet(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const typeParam = url.searchParams.get("type")?.trim() || null;
  if (typeParam && !VALID_FULFILMENT_TYPES.has(typeParam)) {
    return jsonBffError(400, "INVALID_FULFILMENT_TYPE", "Slot type filter is invalid.");
  }
  const fromDate = url.searchParams.get("from")?.trim() || null;
  const toDate = url.searchParams.get("to")?.trim() || null;
  const slotType = parseEnumParam<FulfilmentType>(typeParam, VALID_FULFILMENT_TYPES) ?? null;

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: PICKER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/slots", {
            headers: { Authorization: `Bearer ${accessToken}` },
            params: {
              query: {
                type: slotType,
                from: fromDate,
                to: toDate,
              },
            },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError && error.status === 403) {
          // PICKER_STAFF cannot read /api/v1/admin/slots; fall back to open scheduled slots.
          try {
            const publicData = await unwrapApiResult(
              client.GET("/api/v1/slots", {
                params: {
                  query: {
                    type: slotType,
                    from: fromDate,
                    to: toDate,
                  },
                },
              }),
            );
            return Response.json(
              { items: publicData.items, total: publicData.total },
              { status: 200, headers: { "Cache-Control": "no-store" } },
            );
          } catch (fallbackError) {
            if (fallbackError instanceof ApiClientError) {
              return mapApiClientError(fallbackError, "Slots service is temporarily unavailable.");
            }
            return jsonBffError(503, "SLOTS_SERVICE_UNAVAILABLE", "Unable to load slots.");
          }
        }
        if (error instanceof ApiClientError) {
          return mapApiClientError(error, "Slots service is temporarily unavailable.");
        }
        return jsonBffError(503, "SLOTS_SERVICE_UNAVAILABLE", "Unable to load slots.");
      }
    },
  );
}

export async function handleAdminSlotCreatePost(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not permitted.");
  }
  const body = await parseJsonObject(request);
  if (!body) {
    return jsonBffError(400, "INVALID_JSON", "Request body must be valid JSON.");
  }

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.POST("/api/v1/admin/slots", {
            headers: {
              Authorization: `Bearer ${accessToken}`,
              ...extractForwardedClientHeaders(request, {
                trustProxyHeaders: deps.trustProxyHeaders,
                trustedProxyHosts: deps.trustedProxyHosts,
              }),
            },
            body: body as unknown as SlotCreateRequest,
          }),
        );
        return Response.json(data, { status: 201, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error, "Slots service is temporarily unavailable.");
        }
        return jsonBffError(503, "SLOTS_SERVICE_UNAVAILABLE", "Unable to create slot.");
      }
    },
  );
}

export async function handleAdminSlotsGeneratePost(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not permitted.");
  }
  const body = await parseJsonObject(request);
  if (!body) {
    return jsonBffError(400, "INVALID_JSON", "Request body must be valid JSON.");
  }

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.POST("/api/v1/admin/slots/generate", {
            headers: {
              Authorization: `Bearer ${accessToken}`,
              ...extractForwardedClientHeaders(request, {
                trustProxyHeaders: deps.trustProxyHeaders,
                trustedProxyHosts: deps.trustedProxyHosts,
              }),
            },
            body: body as unknown as SlotGenerateRequest,
          }),
        );
        return Response.json(data, { status: 201, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error, "Slots service is temporarily unavailable.");
        }
        return jsonBffError(503, "SLOTS_SERVICE_UNAVAILABLE", "Unable to generate slots.");
      }
    },
  );
}

export async function handleAdminSlotUpdatePatch(
  request: Request,
  slotId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not permitted.");
  }
  if (!UUID_PATTERN.test(slotId)) {
    return jsonBffError(400, "INVALID_SLOT_ID", "Slot ID must be a valid UUID.");
  }
  const body = await parseJsonObject(request);
  if (!body) {
    return jsonBffError(400, "INVALID_JSON", "Request body must be valid JSON.");
  }

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.PATCH("/api/v1/admin/slots/{slot_id}", {
            headers: {
              Authorization: `Bearer ${accessToken}`,
              ...extractForwardedClientHeaders(request, {
                trustProxyHeaders: deps.trustProxyHeaders,
                trustedProxyHosts: deps.trustedProxyHosts,
              }),
            },
            params: { path: { slot_id: slotId } },
            body: body as unknown as SlotUpdateRequest,
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error, "Slots service is temporarily unavailable.");
        }
        return jsonBffError(503, "SLOTS_SERVICE_UNAVAILABLE", "Unable to update slot.");
      }
    },
  );
}
