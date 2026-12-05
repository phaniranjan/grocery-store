import { unwrapApiResult } from "@/lib/api/client";
import { ApiClientError } from "@/lib/api/errors";
import type { BffHandlerDeps } from "@/lib/auth/bff-handlers";
import { validateSameOriginRequest } from "@/lib/auth/csrf";
import { isValidUuid, parseNonNegativeInt } from "@/lib/catalogue/query";
import { withCustomerSession } from "@/lib/customer-auth/bff-handlers";
import {
  jsonBffError,
  mapBffApiError,
  parseOptionalJsonObject,
} from "@/lib/customer-auth/bff-response";
import type { CustomerOrderCancelRequest, LocalPaymentSimulationRequest } from "@/lib/orders/types";

export async function handleOrdersListGet(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const limit = Math.min(100, Math.max(1, parseNonNegativeInt(url.searchParams.get("limit"), 20)));
  const offset = parseNonNegativeInt(url.searchParams.get("offset"), 0);

  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.GET("/api/v1/orders", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { query: { limit, offset } },
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapBffApiError(error, "Unable to load your orders right now.");
      }
      return jsonBffError(503, "ORDERS_SERVICE_UNAVAILABLE", "Unable to load your orders.");
    }
  });
}

export async function handleOrderDetailGet(
  orderId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!isValidUuid(orderId)) {
    return jsonBffError(400, "INVALID_ORDER_ID", "Invalid order identifier.");
  }

  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.GET("/api/v1/orders/{order_id}", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { path: { order_id: orderId } },
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapBffApiError(error, "Unable to load order details right now.");
      }
      return jsonBffError(503, "ORDERS_SERVICE_UNAVAILABLE", "Unable to load order details.");
    }
  });
}

export async function handleOrderPaymentSessionGet(
  orderId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!isValidUuid(orderId)) {
    return jsonBffError(400, "INVALID_ORDER_ID", "Invalid order identifier.");
  }

  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.GET("/api/v1/orders/{order_id}/payment-session", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { path: { order_id: orderId } },
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapBffApiError(error, "Unable to retrieve payment session right now.");
      }
      return jsonBffError(
        503,
        "ORDERS_SERVICE_UNAVAILABLE",
        "Unable to retrieve payment session.",
      );
    }
  });
}

export async function handleOrderCancelPost(
  request: Request,
  orderId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  if (!isValidUuid(orderId)) {
    return jsonBffError(400, "INVALID_ORDER_ID", "Invalid order identifier.");
  }

  const parsed = await parseOptionalJsonObject(request, "Invalid cancellation request payload.");
  if (!parsed.ok) {
    return parsed.response;
  }

  const body: CustomerOrderCancelRequest = {};
  if (parsed.data.reason !== undefined && parsed.data.reason !== null) {
    if (typeof parsed.data.reason !== "string" || parsed.data.reason.trim().length > 300) {
      return jsonBffError(
        422,
        "INVALID_CANCEL_REASON",
        "Cancellation reason cannot exceed 300 characters.",
      );
    }
    const cleaned = parsed.data.reason.trim();
    if (cleaned) {
      body.reason = cleaned;
    }
  }

  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.POST("/api/v1/orders/{order_id}/cancel", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { path: { order_id: orderId } },
          body,
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapBffApiError(error, "Unable to cancel order right now.");
      }
      return jsonBffError(503, "ORDERS_SERVICE_UNAVAILABLE", "Unable to cancel order.");
    }
  });
}

export async function handleOrderSyncPaymentPost(
  request: Request,
  orderId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  if (!isValidUuid(orderId)) {
    return jsonBffError(400, "INVALID_ORDER_ID", "Invalid order identifier.");
  }

  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.POST("/api/v1/orders/{order_id}/sync-payment", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { path: { order_id: orderId } },
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapBffApiError(error, "Unable to synchronize payment status right now.");
      }
      return jsonBffError(
        503,
        "ORDERS_SERVICE_UNAVAILABLE",
        "Unable to synchronize payment status.",
      );
    }
  });
}

export async function handleOrderSimulatePaymentPost(
  request: Request,
  orderId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  if (!isValidUuid(orderId)) {
    return jsonBffError(400, "INVALID_ORDER_ID", "Invalid order identifier.");
  }

  const parsed = await parseOptionalJsonObject(request, "Invalid simulation payload.");
  if (!parsed.ok) {
    return parsed.response;
  }

  let outcome: LocalPaymentSimulationRequest["outcome"] = "succeeded";
  if (parsed.data.outcome !== undefined && parsed.data.outcome !== null) {
    if (parsed.data.outcome !== "succeeded" && parsed.data.outcome !== "canceled") {
      return jsonBffError(
        422,
        "INVALID_SIMULATION_OUTCOME",
        "Simulation outcome must be 'succeeded' or 'canceled'.",
      );
    }
    outcome = parsed.data.outcome;
  }

  return withCustomerSession(cookieValue, deps, async ({ client, accessToken }) => {
    try {
      const config = await unwrapApiResult(
        client.GET("/api/v1/checkout/config", {
          headers: { Authorization: `Bearer ${accessToken}` },
        }),
      );
      if (config.payment_mode !== "LOCAL_SIMULATED" || config.local_simulation_enabled !== true) {
        return jsonBffError(404, "SIMULATION_DISABLED", "Local payment simulation is not enabled.");
      }

      const data = await unwrapApiResult(
        client.POST("/api/v1/orders/{order_id}/simulate-payment", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { path: { order_id: orderId } },
          body: { outcome },
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      if (error instanceof ApiClientError) {
        return mapBffApiError(error, "Unable to complete simulated payment right now.");
      }
      return jsonBffError(
        503,
        "ORDERS_SERVICE_UNAVAILABLE",
        "Unable to complete simulated payment.",
      );
    }
  });
}
