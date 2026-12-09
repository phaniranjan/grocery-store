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
  MarketingConsentActionRequest,
  NotificationCategory,
  NotificationStatus,
  UpdateNotificationPreferencesRequest,
} from "@/lib/notifications/types";

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const VALID_CATEGORIES: ReadonlySet<string> = new Set<NotificationCategory>([
  "TRANSACTIONAL",
  "MARKETING",
]);

const VALID_STATUSES: ReadonlySet<string> = new Set<NotificationStatus>([
  "PENDING",
  "SENT",
  "FAILED",
  "DEAD_LETTER",
  "SKIPPED",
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

function parseCategory(raw: string | null): NotificationCategory | undefined {
  const trimmed = raw?.trim().toUpperCase();
  if (!trimmed || !VALID_CATEGORIES.has(trimmed)) {
    return undefined;
  }
  return trimmed as NotificationCategory;
}

function parseStatus(raw: string | null): NotificationStatus | undefined {
  const trimmed = raw?.trim().toUpperCase();
  if (!trimmed || !VALID_STATUSES.has(trimmed)) {
    return undefined;
  }
  return trimmed as NotificationStatus;
}

function parseUuid(raw: string | null): string | undefined {
  const trimmed = raw?.trim();
  if (!trimmed || !UUID_PATTERN.test(trimmed)) {
    return undefined;
  }
  return trimmed;
}

export async function handleCustomerNotificationPreferencesGet(
  rawCookie: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  return withCustomerSession(rawCookie, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.GET("/api/v1/notifications/preferences", {
          headers: { Authorization: `Bearer ${accessToken}` },
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      return mapError(
        error,
        "NOTIFICATION_PREFERENCES_UNAVAILABLE",
        "Unable to load notification preferences.",
      );
    }
  });
}

export async function handleCustomerNotificationPreferencesPatch(
  request: Request,
  rawCookie: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  const parsed = await parseRequiredJsonObject(request, "Invalid notification preferences payload.");
  if (!parsed.ok) {
    return parsed.response;
  }

  const record = parsed.data;
  const body: UpdateNotificationPreferencesRequest = {};
  if ("transactional_email_enabled" in record) {
    if (typeof record.transactional_email_enabled !== "boolean") {
      return jsonBffError(
        422,
        "INVALID_PREFERENCE_VALUE",
        "transactional_email_enabled must be a boolean.",
      );
    }
    body.transactional_email_enabled = record.transactional_email_enabled;
  }
  if ("marketing_email_consent" in record) {
    if (typeof record.marketing_email_consent !== "boolean") {
      return jsonBffError(
        422,
        "INVALID_PREFERENCE_VALUE",
        "marketing_email_consent must be a boolean.",
      );
    }
    body.marketing_email_consent = record.marketing_email_consent;
  }
  if (typeof record.consent_source === "string" && record.consent_source.trim()) {
    body.consent_source = record.consent_source.trim().slice(0, 64);
  }
  if (
    body.transactional_email_enabled === undefined &&
    body.marketing_email_consent === undefined
  ) {
    return jsonBffError(
      422,
      "INVALID_PREFERENCE_PAYLOAD",
      "At least one notification preference must be supplied.",
    );
  }

  return withCustomerSession(rawCookie, deps, async ({ client, accessToken }) => {
    try {
      const forwarded = extractForwardedClientHeaders(request);
      const data = await unwrapApiResult(
        client.PATCH("/api/v1/notifications/preferences", {
          headers: { Authorization: `Bearer ${accessToken}`, ...forwarded },
          body,
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      return mapError(
        error,
        "NOTIFICATION_PREFERENCES_UPDATE_FAILED",
        "Unable to save notification preferences.",
      );
    }
  });
}

export async function handleCustomerMarketingConsentPost(
  request: Request,
  rawCookie: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  const parsed = await parseRequiredJsonObject(request, "Invalid marketing consent payload.");
  if (!parsed.ok) {
    return parsed.response;
  }

  const record = parsed.data;
  if (typeof record.consent_granted !== "boolean") {
    return jsonBffError(
      422,
      "INVALID_CONSENT_PAYLOAD",
      "consent_granted must be a boolean.",
    );
  }
  const source =
    typeof record.source === "string" && record.source.trim()
      ? record.source.trim().slice(0, 64)
      : "NOTIFICATIONS_PAGE";

  const body: MarketingConsentActionRequest = {
    consent_granted: record.consent_granted,
    source,
  };

  return withCustomerSession(rawCookie, deps, async ({ client, accessToken }) => {
    try {
      const forwarded = extractForwardedClientHeaders(request);
      const data = await unwrapApiResult(
        client.POST("/api/v1/notifications/consent", {
          headers: { Authorization: `Bearer ${accessToken}`, ...forwarded },
          body,
        }),
      );
      return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    } catch (error) {
      return mapError(
        error,
        "MARKETING_CONSENT_UPDATE_FAILED",
        "Unable to update marketing consent.",
      );
    }
  });
}

export async function handleCustomerNotificationHistoryGet(
  request: Request,
  rawCookie: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const category = parseCategory(url.searchParams.get("category"));
  const limit = parseNonNegativeInt(url.searchParams.get("limit"), 20);
  const offset = parseNonNegativeInt(url.searchParams.get("offset"), 0);

  return withCustomerSession(rawCookie, deps, async ({ client, accessToken }) => {
    try {
      const data = await unwrapApiResult(
        client.GET("/api/v1/notifications/history", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: {
            query: {
              ...(category ? { category } : {}),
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
        "NOTIFICATION_HISTORY_UNAVAILABLE",
        "Unable to load notification history.",
      );
    }
  });
}

export async function handleAdminNotificationsGet(
  request: Request,
  rawCookie: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const status = parseStatus(url.searchParams.get("status"));
  const category = parseCategory(url.searchParams.get("category"));
  const eventType = url.searchParams.get("event_type")?.trim() || undefined;
  const orderId = parseUuid(url.searchParams.get("order_id"));
  const customerId = parseUuid(url.searchParams.get("customer_id"));
  const limit = parseNonNegativeInt(url.searchParams.get("limit"), 25);
  const offset = parseNonNegativeInt(url.searchParams.get("offset"), 0);

  return withAdminSession(
    rawCookie,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/notifications", {
            headers: { Authorization: `Bearer ${accessToken}` },
            params: {
              query: {
                ...(status ? { status } : {}),
                ...(category ? { category } : {}),
                ...(eventType ? { event_type: eventType } : {}),
                ...(orderId ? { order_id: orderId } : {}),
                ...(customerId ? { customer_id: customerId } : {}),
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
          "ADMIN_NOTIFICATIONS_UNAVAILABLE",
          "Unable to load notifications.",
        );
      }
    },
  );
}

export async function handleAdminNotificationDetailGet(
  notificationId: string,
  rawCookie: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!UUID_PATTERN.test(notificationId)) {
    return jsonBffError(400, "INVALID_NOTIFICATION_ID", "Invalid notification ID.");
  }

  return withAdminSession(
    rawCookie,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const data = await unwrapApiResult(
          client.GET("/api/v1/admin/notifications/{notification_id}", {
            headers: { Authorization: `Bearer ${accessToken}` },
            params: { path: { notification_id: notificationId } },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        return mapError(
          error,
          "ADMIN_NOTIFICATION_DETAIL_UNAVAILABLE",
          "Unable to load notification details.",
        );
      }
    },
  );
}

export async function handleAdminNotificationRetryPost(
  notificationId: string,
  request: Request,
  rawCookie: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }
  if (!UUID_PATTERN.test(notificationId)) {
    return jsonBffError(400, "INVALID_NOTIFICATION_ID", "Invalid notification ID.");
  }

  return withAdminSession(
    rawCookie,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ client, accessToken }) => {
      try {
        const forwarded = extractForwardedClientHeaders(request);
        const data = await unwrapApiResult(
          client.POST("/api/v1/admin/notifications/{notification_id}/retry", {
            headers: { Authorization: `Bearer ${accessToken}`, ...forwarded },
            params: { path: { notification_id: notificationId } },
          }),
        );
        return Response.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
      } catch (error) {
        return mapError(
          error,
          "ADMIN_NOTIFICATION_RETRY_FAILED",
          "Unable to retry notification delivery.",
        );
      }
    },
  );
}
