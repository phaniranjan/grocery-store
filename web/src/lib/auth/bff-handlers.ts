import { createHash } from "node:crypto";
import { createApiClient, unwrapApiResult, type ApiClient } from "@/lib/api/client";
import { ApiClientError } from "@/lib/api/errors";
import { extractForwardedClientHeaders, validateSameOriginRequest } from "@/lib/auth/csrf";
import { isStaffPortalRole, type AuthenticatedUser, type UserRole } from "@/lib/auth/roles";
import {
  DEFAULT_REFRESH_TTL_SECONDS,
  buildSessionCookieOptions,
  getSessionCookieName,
  isAccessTokenExpired,
  isProductionRuntime,
  sealSessionCookie,
  serializeSetCookieHeader,
  unsealSessionCookie,
  type SessionKeyring,
  type StoredSession,
} from "@/lib/auth/session";
import { getServerApiBaseUrl } from "@/lib/env";
import {
  attachCorrelationHeaders,
  getActiveCorrelationId,
  resolveCorrelationId,
  runWithCorrelationContext,
} from "@/lib/observability";

export interface BffHandlerDeps {
  apiBaseUrl?: string;
  fetch?: typeof globalThis.fetch;
  keyring?: SessionKeyring;
  isProduction?: boolean;
  nowMs?: number;
  trustProxyHeaders?: boolean;
  trustedProxyHosts?: string;
  allowedRoles?: ReadonlySet<UserRole>;
  request?: Request;
  correlationId?: string;
}

function jsonError(status: number, code: string, message: string, headers?: HeadersInit): Response {
  return Response.json(
    {
      error: {
        code,
        message,
      },
    },
    { status, headers },
  );
}

function mapAuthFailureToResponse(error: ApiClientError): Response {
  if (error.code === "INACTIVE_ACCOUNT") {
    return jsonError(
      403,
      "INACTIVE_ACCOUNT",
      "This account is inactive. Please contact a store administrator.",
    );
  }
  if (error.status === 401) {
    return jsonError(401, error.code, "Invalid email or password.");
  }
  if (error.status === 429) {
    return jsonError(
      429,
      error.code,
      "Too many sign-in attempts. Please wait a few minutes and try again.",
    );
  }
  if (error.status === 422) {
    return jsonError(
      422,
      error.code,
      "Please enter a valid work email address and password.",
    );
  }
  if (error.status === 0 || error.status >= 500) {
    return jsonError(
      503,
      "AUTH_SERVICE_UNAVAILABLE",
      "Authentication service is temporarily unavailable. Please try again shortly.",
    );
  }
  return jsonError(error.status, error.code, error.message);
}

async function bestEffortRevokeTokens(
  client: ApiClient,
  accessToken: string,
  refreshToken: string,
): Promise<void> {
  try {
    await client.POST("/api/v1/auth/logout", {
      headers: {
        Authorization: `Bearer ${accessToken}`,
      },
      body: { refresh_token: refreshToken },
    });
  } catch {
    // Best-effort revocation; caller response remains authoritative
  }
}

function buildClearedCookieHeader(isProd: boolean): string {
  return serializeSetCookieHeader(
    getSessionCookieName(isProd),
    "",
    buildSessionCookieOptions({ maxAgeSeconds: 0, isProduction: isProd }),
  );
}

function buildActiveCookieHeader(params: {
  session: StoredSession;
  maxAgeSeconds: number;
  keyring?: SessionKeyring;
  isProd: boolean;
}): string {
  const sealed = sealSessionCookie(params.session, { keyring: params.keyring });
  return serializeSetCookieHeader(
    getSessionCookieName(params.isProd),
    sealed,
    buildSessionCookieOptions({
      maxAgeSeconds: params.maxAgeSeconds,
      isProduction: params.isProd,
    }),
  );
}

type RotateAdminSessionResult =
  | { ok: true; user: AuthenticatedUser; accessToken: string; cookieHeader: string }
  | { ok: false; response: Response };

const inFlightAdminRotations = new Map<string, Promise<RotateAdminSessionResult>>();
const fetchFnIds = new WeakMap<typeof globalThis.fetch, number>();
let nextFetchFnId = 1;

function getFetchFnId(fetchImpl: typeof globalThis.fetch): number {
  const existing = fetchFnIds.get(fetchImpl);
  if (existing !== undefined) {
    return existing;
  }
  const assigned = nextFetchFnId;
  nextFetchFnId += 1;
  fetchFnIds.set(fetchImpl, assigned);
  return assigned;
}

async function rotateSessionAndFetchUser(params: {
  client: ApiClient;
  apiBaseUrl: string;
  fetchImpl: typeof globalThis.fetch;
  session: StoredSession;
  nowSec: number;
  keyring?: SessionKeyring;
  isProd: boolean;
}): Promise<RotateAdminSessionResult> {
  const clearCookieHeader = buildClearedCookieHeader(params.isProd);
  const rexp = params.session.rexp ?? params.nowSec + DEFAULT_REFRESH_TTL_SECONDS;
  if (rexp <= params.nowSec) {
    return {
      ok: false,
      response: jsonError(
        401,
        "SESSION_EXPIRED",
        "Your session has expired. Please sign in again.",
        { "Set-Cookie": clearCookieHeader, "Cache-Control": "no-store" },
      ),
    };
  }

  // Coalesce concurrent refreshes sharing the same refresh token in this BFF instance
  // so single-use backend refresh-token rotation does not trip replay revocation.
  const tokenDigest = createHash("sha256").update(params.session.rt).digest("hex");
  const keyVersion = params.keyring?.activeVersion ?? "env";
  const inflightKey = `${params.apiBaseUrl}|${getFetchFnId(params.fetchImpl)}|${params.isProd ? "1" : "0"}|${keyVersion}|${tokenDigest}`;

  const existing = inFlightAdminRotations.get(inflightKey);
  if (existing) {
    return existing;
  }

  const rotationPromise = executeRotateSessionAndFetchUser(params).finally(() => {
    if (inFlightAdminRotations.get(inflightKey) === rotationPromise) {
      inFlightAdminRotations.delete(inflightKey);
    }
  });
  inFlightAdminRotations.set(inflightKey, rotationPromise);
  return rotationPromise;
}

async function executeRotateSessionAndFetchUser(params: {
  client: ApiClient;
  session: StoredSession;
  nowSec: number;
  keyring?: SessionKeyring;
  isProd: boolean;
}): Promise<RotateAdminSessionResult> {
  const clearCookieHeader = buildClearedCookieHeader(params.isProd);
  const rexp = params.session.rexp ?? params.nowSec + DEFAULT_REFRESH_TTL_SECONDS;
  if (rexp <= params.nowSec) {
    return {
      ok: false,
      response: jsonError(
        401,
        "SESSION_EXPIRED",
        "Your session has expired. Please sign in again.",
        { "Set-Cookie": clearCookieHeader, "Cache-Control": "no-store" },
      ),
    };
  }

  try {
    const rotated = await unwrapApiResult(
      params.client.POST("/api/v1/auth/refresh", {
        body: { refresh_token: params.session.rt },
      }),
    );

    const remainingRefreshSeconds = rexp - params.nowSec;
    if (remainingRefreshSeconds <= 0) {
      await bestEffortRevokeTokens(params.client, rotated.access_token, rotated.refresh_token);
      return {
        ok: false,
        response: jsonError(
          401,
          "SESSION_EXPIRED",
          "Your session has expired. Please sign in again.",
          { "Set-Cookie": clearCookieHeader, "Cache-Control": "no-store" },
        ),
      };
    }

    let me: AuthenticatedUser;
    try {
      me = await unwrapApiResult(
        params.client.GET("/api/v1/auth/me", {
          headers: {
            Authorization: `Bearer ${rotated.access_token}`,
          },
        }),
      );
    } catch (meError) {
      await bestEffortRevokeTokens(params.client, rotated.access_token, rotated.refresh_token);
      throw meError;
    }

    if (!isStaffPortalRole(me.role)) {
      await bestEffortRevokeTokens(params.client, rotated.access_token, rotated.refresh_token);
      return {
        ok: false,
        response: jsonError(
          403,
          "ADMIN_ROLE_REQUIRED",
          "Staff role is required to access the Operations Portal.",
          { "Set-Cookie": clearCookieHeader, "Cache-Control": "no-store" },
        ),
      };
    }

    const boundedAccessExp = Math.min(params.nowSec + rotated.expires_in, rexp);
    const cookieHeader = buildActiveCookieHeader({
      session: {
        at: rotated.access_token,
        rt: rotated.refresh_token,
        exp: boundedAccessExp,
        rexp,
        role: me.role,
      },
      maxAgeSeconds: remainingRefreshSeconds,
      keyring: params.keyring,
      isProd: params.isProd,
    });

    return { ok: true, user: me, accessToken: rotated.access_token, cookieHeader };
  } catch (error) {
    if (error instanceof ApiClientError && (error.status === 401 || error.status === 403)) {
      return {
        ok: false,
        response: jsonError(
          401,
          error.code || "SESSION_EXPIRED",
          "Your session has expired or been revoked. Please sign in again.",
          { "Set-Cookie": clearCookieHeader, "Cache-Control": "no-store" },
        ),
      };
    }
    return {
      ok: false,
      response: jsonError(
        503,
        "AUTH_SERVICE_UNAVAILABLE",
        "Unable to refresh session right now.",
        { "Cache-Control": "no-store" },
      ),
    };
  }
}

export async function handleAdminLoginPost(
  request: Request,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  let rawBody: unknown;
  try {
    rawBody = await request.json();
  } catch {
    return jsonError(400, "INVALID_REQUEST", "Please enter both your work email and password.");
  }

  if (
    typeof rawBody !== "object" ||
    rawBody === null ||
    typeof (rawBody as Record<string, unknown>).email !== "string" ||
    typeof (rawBody as Record<string, unknown>).password !== "string"
  ) {
    return jsonError(400, "INVALID_REQUEST", "Please enter both your work email and password.");
  }

  const email = (rawBody as { email: string }).email.trim();
  const password = (rawBody as { password: string }).password;
  if (!email || !password) {
    return jsonError(400, "INVALID_REQUEST", "Please enter both your work email and password.");
  }

  const client = createApiClient({
    baseUrl: deps.apiBaseUrl ?? getServerApiBaseUrl(),
    fetch: deps.fetch,
  });

  const forwardedHeaders = extractForwardedClientHeaders(request, {
    trustProxyHeaders: deps.trustProxyHeaders,
    trustedProxyHosts: deps.trustedProxyHosts,
  });

  try {
    const tokens = await unwrapApiResult(
      client.POST("/api/v1/auth/login", {
        body: { email, password },
        ...(Object.keys(forwardedHeaders).length > 0 ? { headers: forwardedHeaders } : {}),
      }),
    );

    let me: AuthenticatedUser;
    try {
      me = await unwrapApiResult(
        client.GET("/api/v1/auth/me", {
          headers: {
            Authorization: `Bearer ${tokens.access_token}`,
          },
        }),
      );
    } catch (meError) {
      await bestEffortRevokeTokens(client, tokens.access_token, tokens.refresh_token);
      throw meError;
    }

    if (!isStaffPortalRole(me.role)) {
      await bestEffortRevokeTokens(client, tokens.access_token, tokens.refresh_token);
      return jsonError(
        403,
        "ADMIN_ROLE_REQUIRED",
        "Staff role is required to access the Operations Portal.",
      );
    }

    const nowSec = Math.floor((deps.nowMs ?? Date.now()) / 1000);
    const rexp = nowSec + DEFAULT_REFRESH_TTL_SECONDS;
    const isProd = deps.isProduction ?? isProductionRuntime();
    const cookieHeader = buildActiveCookieHeader({
      session: {
        at: tokens.access_token,
        rt: tokens.refresh_token,
        exp: nowSec + tokens.expires_in,
        rexp,
        role: me.role,
      },
      maxAgeSeconds: DEFAULT_REFRESH_TTL_SECONDS,
      keyring: deps.keyring,
      isProd,
    });

    return Response.json(
      { user: me },
      {
        status: 200,
        headers: {
          "Set-Cookie": cookieHeader,
          "Cache-Control": "no-store",
        },
      },
    );
  } catch (error) {
    if (error instanceof ApiClientError) {
      return mapAuthFailureToResponse(error);
    }
    return jsonError(
      503,
      "AUTH_SERVICE_UNAVAILABLE",
      "Authentication service is temporarily unavailable. Please try again shortly.",
    );
  }
}

export async function handleAuthMeGet(
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const isProd = deps.isProduction ?? isProductionRuntime();
  const clearCookieHeader = buildClearedCookieHeader(isProd);

  const nowSec = Math.floor((deps.nowMs ?? Date.now()) / 1000);
  const session = unsealSessionCookie(cookieValue, {
    keyring: deps.keyring,
    nowSeconds: nowSec,
  });
  if (!session) {
    return jsonError(401, "UNAUTHENTICATED", "Authentication required.", {
      "Set-Cookie": clearCookieHeader,
      "Cache-Control": "no-store",
    });
  }

  const apiBaseUrl = (deps.apiBaseUrl ?? getServerApiBaseUrl()).replace(/\/+$/, "");
  const fetchImpl = deps.fetch ?? globalThis.fetch;
  const client = createApiClient({
    baseUrl: apiBaseUrl,
    fetch: fetchImpl,
  });

  if (isAccessTokenExpired(session, nowSec)) {
    const refreshed = await rotateSessionAndFetchUser({
      client,
      apiBaseUrl,
      fetchImpl,
      session,
      nowSec,
      keyring: deps.keyring,
      isProd,
    });
    if (!refreshed.ok) {
      return refreshed.response;
    }
    return Response.json(
      { user: refreshed.user },
      {
        status: 200,
        headers: {
          "Set-Cookie": refreshed.cookieHeader,
          "Cache-Control": "no-store",
        },
      },
    );
  }

  try {
    const me = await unwrapApiResult(
      client.GET("/api/v1/auth/me", {
        headers: {
          Authorization: `Bearer ${session.at}`,
        },
      }),
    );

    if (!isStaffPortalRole(me.role)) {
      await bestEffortRevokeTokens(client, session.at, session.rt);
      return jsonError(
        403,
        "ADMIN_ROLE_REQUIRED",
        "Staff role is required to access the Operations Portal.",
        {
          "Set-Cookie": clearCookieHeader,
          "Cache-Control": "no-store",
        },
      );
    }

    return Response.json(
      { user: me },
      {
        status: 200,
        headers: { "Cache-Control": "no-store" },
      },
    );
  } catch (error) {
    if (error instanceof ApiClientError && error.status === 401) {
      const refreshed = await rotateSessionAndFetchUser({
        client,
        apiBaseUrl,
        fetchImpl,
        session,
        nowSec,
        keyring: deps.keyring,
        isProd,
      });
      if (!refreshed.ok) {
        return refreshed.response;
      }
      return Response.json(
        { user: refreshed.user },
        {
          status: 200,
          headers: {
            "Set-Cookie": refreshed.cookieHeader,
            "Cache-Control": "no-store",
          },
        },
      );
    }
    return jsonError(
      503,
      "AUTH_SERVICE_UNAVAILABLE",
      "Unable to verify authenticated session.",
      { "Cache-Control": "no-store" },
    );
  }
}

export async function handleAuthRefreshPost(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  const isProd = deps.isProduction ?? isProductionRuntime();
  const clearCookieHeader = buildClearedCookieHeader(isProd);
  const nowSec = Math.floor((deps.nowMs ?? Date.now()) / 1000);
  const session = unsealSessionCookie(cookieValue, {
    keyring: deps.keyring,
    nowSeconds: nowSec,
  });

  if (!session) {
    return jsonError(
      401,
      "SESSION_EXPIRED",
      "Your session has expired. Please sign in again.",
      { "Set-Cookie": clearCookieHeader, "Cache-Control": "no-store" },
    );
  }

  const apiBaseUrl = (deps.apiBaseUrl ?? getServerApiBaseUrl()).replace(/\/+$/, "");
  const fetchImpl = deps.fetch ?? globalThis.fetch;
  const client = createApiClient({
    baseUrl: apiBaseUrl,
    fetch: fetchImpl,
  });

  const refreshed = await rotateSessionAndFetchUser({
    client,
    apiBaseUrl,
    fetchImpl,
    session,
    nowSec,
    keyring: deps.keyring,
    isProd,
  });

  if (!refreshed.ok) {
    return refreshed.response;
  }

  return Response.json(
    { user: refreshed.user },
    {
      status: 200,
      headers: {
        "Set-Cookie": refreshed.cookieHeader,
        "Cache-Control": "no-store",
      },
    },
  );
}

async function revokeOnBackend(
  client: ApiClient,
  accessToken: string,
  refreshToken: string,
): Promise<"revoked" | "unauthenticated" | "unavailable"> {
  try {
    await unwrapApiResult(
      client.POST("/api/v1/auth/logout", {
        headers: {
          Authorization: `Bearer ${accessToken}`,
        },
        body: { refresh_token: refreshToken },
      }),
    );
    return "revoked";
  } catch (error) {
    if (error instanceof ApiClientError && (error.status === 401 || error.status === 403)) {
      return "unauthenticated";
    }
    return "unavailable";
  }
}

export async function handleAuthLogoutPost(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  const isProd = deps.isProduction ?? isProductionRuntime();
  const clearCookieHeader = buildClearedCookieHeader(isProd);
  const nowSec = Math.floor((deps.nowMs ?? Date.now()) / 1000);
  const session = unsealSessionCookie(cookieValue, {
    keyring: deps.keyring,
    nowSeconds: nowSec,
  });

  if (!session) {
    return Response.json(
      { ok: true },
      {
        status: 200,
        headers: {
          "Set-Cookie": clearCookieHeader,
          "Cache-Control": "no-store",
        },
      },
    );
  }

  const client = createApiClient({
    baseUrl: deps.apiBaseUrl ?? getServerApiBaseUrl(),
    fetch: deps.fetch,
  });

  if (!isAccessTokenExpired(session, nowSec)) {
    const directOutcome = await revokeOnBackend(client, session.at, session.rt);
    if (directOutcome === "revoked") {
      return Response.json(
        { ok: true },
        {
          status: 200,
          headers: {
            "Set-Cookie": clearCookieHeader,
            "Cache-Control": "no-store",
          },
        },
      );
    }
    if (directOutcome === "unavailable") {
      return jsonError(
        503,
        "LOGOUT_FAILED",
        "Unable to sign out right now because the authentication service could not be reached. Please try again.",
        { "Cache-Control": "no-store" },
      );
    }
  }

  // Access token is expired or rejected with 401: refresh once so we can revoke the family.
  try {
    const rotated = await unwrapApiResult(
      client.POST("/api/v1/auth/refresh", {
        body: { refresh_token: session.rt },
      }),
    );

    const rotatedOutcome = await revokeOnBackend(
      client,
      rotated.access_token,
      rotated.refresh_token,
    );
    if (rotatedOutcome === "unavailable") {
      const rexp = session.rexp ?? nowSec + DEFAULT_REFRESH_TTL_SECONDS;
      const remainingRefreshSeconds = Math.max(0, rexp - nowSec);
      const headers: HeadersInit = { "Cache-Control": "no-store" };
      if (remainingRefreshSeconds > 0) {
        headers["Set-Cookie"] = buildActiveCookieHeader({
          session: {
            at: rotated.access_token,
            rt: rotated.refresh_token,
            exp: Math.min(nowSec + rotated.expires_in, rexp),
            rexp,
          },
          maxAgeSeconds: remainingRefreshSeconds,
          keyring: deps.keyring,
          isProd,
        });
      }
      return jsonError(
        503,
        "LOGOUT_FAILED",
        "Unable to sign out right now because the authentication service could not be reached. Please try again.",
        headers,
      );
    }

    return Response.json(
      { ok: true },
      {
        status: 200,
        headers: {
          "Set-Cookie": clearCookieHeader,
          "Cache-Control": "no-store",
        },
      },
    );
  } catch (error) {
    if (error instanceof ApiClientError && (error.status === 401 || error.status === 403)) {
      // Refresh token is already expired, revoked, or invalid on backend.
      return Response.json(
        { ok: true },
        {
          status: 200,
          headers: {
            "Set-Cookie": clearCookieHeader,
            "Cache-Control": "no-store",
          },
        },
      );
    }
    return jsonError(
      503,
      "LOGOUT_FAILED",
      "Unable to sign out right now because the authentication service could not be reached. Please try again.",
      { "Cache-Control": "no-store" },
    );
  }
}

function withCookieAndNoStore(response: Response, cookieHeader: string): Response {
  const headers = new Headers(response.headers);
  headers.append("Set-Cookie", cookieHeader);
  headers.set("Cache-Control", "no-store");
  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers,
  });
}

export async function withAdminSession(
  cookieValue: string | undefined,
  deps: BffHandlerDeps,
  action: (params: {
    client: ApiClient;
    accessToken: string;
    apiBaseUrl: string;
    fetchImpl: typeof globalThis.fetch;
  }) => Promise<Response>,
): Promise<Response> {
  const correlationId = resolveCorrelationId(
    deps.correlationId ?? deps.request ?? getActiveCorrelationId(),
  );
  const response = await runWithCorrelationContext(correlationId, async () =>
    _withAdminSessionInner(cookieValue, deps, action),
  );
  const headers = attachCorrelationHeaders(response.headers, correlationId);
  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers,
  });
}

async function _withAdminSessionInner(
  cookieValue: string | undefined,
  deps: BffHandlerDeps,
  action: (params: {
    client: ApiClient;
    accessToken: string;
    apiBaseUrl: string;
    fetchImpl: typeof globalThis.fetch;
  }) => Promise<Response>,
): Promise<Response> {
  const isProd = deps.isProduction ?? isProductionRuntime();
  const clearCookieHeader = buildClearedCookieHeader(isProd);
  const nowSec = Math.floor((deps.nowMs ?? Date.now()) / 1000);
  const session = unsealSessionCookie(cookieValue, {
    keyring: deps.keyring,
    nowSeconds: nowSec,
  });

  if (!session) {
    return jsonError(401, "UNAUTHENTICATED", "Authentication required.", {
      "Set-Cookie": clearCookieHeader,
      "Cache-Control": "no-store",
    });
  }

  if (session.role) {
    if (!isStaffPortalRole(session.role)) {
      return jsonError(
        403,
        "ADMIN_ROLE_REQUIRED",
        "Staff role is required to access the Operations Portal.",
        {
          "Set-Cookie": clearCookieHeader,
          "Cache-Control": "no-store",
        },
      );
    }
    if (deps.allowedRoles && !deps.allowedRoles.has(session.role)) {
      return jsonError(
        403,
        "INSUFFICIENT_PERMISSIONS",
        "Your role does not permit this operation.",
        { "Cache-Control": "no-store" },
      );
    }
  }

  const apiBaseUrl = (deps.apiBaseUrl ?? getServerApiBaseUrl()).replace(/\/+$/, "");
  const fetchImpl = deps.fetch ?? globalThis.fetch;
  const client = createApiClient({ baseUrl: apiBaseUrl, fetch: fetchImpl });

  if (isAccessTokenExpired(session, nowSec)) {
    const refreshed = await rotateSessionAndFetchUser({
      client,
      apiBaseUrl,
      fetchImpl,
      session,
      nowSec,
      keyring: deps.keyring,
      isProd,
    });
    if (!refreshed.ok) {
      return refreshed.response;
    }
    if (deps.allowedRoles && !deps.allowedRoles.has(refreshed.user.role)) {
      return withCookieAndNoStore(
        jsonError(
          403,
          "INSUFFICIENT_PERMISSIONS",
          "Your role does not permit this operation.",
        ),
        refreshed.cookieHeader,
      );
    }

    const response = await action({
      client,
      accessToken: refreshed.accessToken,
      apiBaseUrl,
      fetchImpl,
    });
    return withCookieAndNoStore(response, refreshed.cookieHeader);
  }

  const initialResponse = await action({
    client,
    accessToken: session.at,
    apiBaseUrl,
    fetchImpl,
  });

  if (initialResponse.status !== 401) {
    const headers = new Headers(initialResponse.headers);
    headers.set("Cache-Control", "no-store");
    return new Response(initialResponse.body, {
      status: initialResponse.status,
      statusText: initialResponse.statusText,
      headers,
    });
  }

  const refreshed = await rotateSessionAndFetchUser({
    client,
    apiBaseUrl,
    fetchImpl,
    session,
    nowSec,
    keyring: deps.keyring,
    isProd,
  });
  if (!refreshed.ok) {
    return refreshed.response;
  }
  if (deps.allowedRoles && !deps.allowedRoles.has(refreshed.user.role)) {
    return withCookieAndNoStore(
      jsonError(
        403,
        "INSUFFICIENT_PERMISSIONS",
        "Your role does not permit this operation.",
      ),
      refreshed.cookieHeader,
    );
  }

  const retriedResponse = await action({
    client,
    accessToken: refreshed.accessToken,
    apiBaseUrl,
    fetchImpl,
  });
  return withCookieAndNoStore(retriedResponse, refreshed.cookieHeader);
}
