import { createHash } from "node:crypto";
import { createApiClient, unwrapApiResult, type ApiClient } from "@/lib/api/client";
import { ApiClientError } from "@/lib/api/errors";
import type { BffHandlerDeps } from "@/lib/auth/bff-handlers";
import { getCustomerSessionCookieName } from "@/lib/auth/cookie-config";
import { extractForwardedClientHeaders, validateSameOriginRequest } from "@/lib/auth/csrf";
import type { AuthenticatedUser } from "@/lib/auth/roles";
import {
  DEFAULT_REFRESH_TTL_SECONDS,
  buildSessionCookieOptions,
  isAccessTokenExpired,
  isProductionRuntime,
  sealSessionCookie,
  serializeSetCookieHeader,
  unsealSessionCookie,
  type SessionKeyring,
  type StoredSession,
} from "@/lib/auth/session";
import type { CustomerProfileResponse, SubstitutionPreference } from "@/lib/cart/types";
import { normalizeAndValidatePhone } from "@/lib/customers/phone";
import { getServerApiBaseUrl } from "@/lib/env";
import {
  attachCorrelationHeaders,
  getActiveCorrelationId,
  resolveCorrelationId,
  runWithCorrelationContext,
} from "@/lib/observability";

function jsonError(
  status: number,
  code: string,
  message: string,
  headers?: HeadersInit,
  details?: Record<string, unknown> | unknown[] | null,
): Response {
  return Response.json(
    {
      error: {
        code,
        message,
        ...(details !== undefined && details !== null ? { details } : {}),
      },
    },
    { status, headers },
  );
}

function buildClearedCustomerCookie(isProd: boolean): string {
  return serializeSetCookieHeader(
    getCustomerSessionCookieName(isProd),
    "",
    buildSessionCookieOptions({ maxAgeSeconds: 0, isProduction: isProd }),
  );
}

function buildActiveCustomerCookie(params: {
  session: StoredSession;
  maxAgeSeconds: number;
  keyring?: SessionKeyring;
  isProd: boolean;
}): string {
  const sealed = sealSessionCookie(params.session, { keyring: params.keyring });
  return serializeSetCookieHeader(
    getCustomerSessionCookieName(params.isProd),
    sealed,
    buildSessionCookieOptions({
      maxAgeSeconds: params.maxAgeSeconds,
      isProduction: params.isProd,
    }),
  );
}

async function bestEffortRevoke(
  client: ApiClient,
  accessToken: string,
  refreshToken: string,
): Promise<void> {
  try {
    await client.POST("/api/v1/auth/logout", {
      headers: { Authorization: `Bearer ${accessToken}` },
      body: { refresh_token: refreshToken },
    });
  } catch {
    // Best-effort cleanup
  }
}

async function revokeCustomerOnBackend(
  client: ApiClient,
  accessToken: string,
  refreshToken: string,
): Promise<"revoked" | "unauthenticated" | "unavailable"> {
  try {
    await unwrapApiResult(
      client.POST("/api/v1/auth/logout", {
        headers: { Authorization: `Bearer ${accessToken}` },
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

async function verifyCustomerIdentity(
  client: ApiClient,
  accessToken: string,
): Promise<{ user: AuthenticatedUser; profile: CustomerProfileResponse }> {
  const user = await unwrapApiResult(
    client.GET("/api/v1/auth/me", {
      headers: { Authorization: `Bearer ${accessToken}` },
    }),
  );
  const profile = await unwrapApiResult(
    client.GET("/api/v1/customers/me", {
      headers: { Authorization: `Bearer ${accessToken}` },
    }),
  );
  return { user, profile };
}

type RotateCustomerSessionResult =
  | {
      ok: true;
      user: AuthenticatedUser;
      profile: CustomerProfileResponse;
      accessToken: string;
      cookieHeader: string;
    }
  | { ok: false; clearCookie: boolean; status: number; code: string; message: string };

const inFlightCustomerRotations = new Map<string, Promise<RotateCustomerSessionResult>>();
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

async function rotateCustomerSession(params: {
  client: ApiClient;
  apiBaseUrl: string;
  fetchImpl: typeof globalThis.fetch;
  session: StoredSession;
  nowSec: number;
  keyring?: SessionKeyring;
  isProd: boolean;
}): Promise<RotateCustomerSessionResult> {
  const rexp = params.session.rexp ?? params.nowSec + DEFAULT_REFRESH_TTL_SECONDS;
  if (rexp <= params.nowSec) {
    return {
      ok: false,
      clearCookie: true,
      status: 401,
      code: "SESSION_EXPIRED",
      message: "Your session has expired. Please sign in again.",
    };
  }

  // Coalesce concurrent refreshes sharing the same refresh token in this BFF instance
  // so single-use backend refresh-token rotation does not trip replay revocation.
  const tokenDigest = createHash("sha256").update(params.session.rt).digest("hex");
  const keyVersion = params.keyring?.activeVersion ?? "env";
  const inflightKey = `${params.apiBaseUrl}|${getFetchFnId(params.fetchImpl)}|${params.isProd ? "1" : "0"}|${keyVersion}|${tokenDigest}`;

  const existing = inFlightCustomerRotations.get(inflightKey);
  if (existing) {
    return existing;
  }

  const rotationPromise = executeRotateCustomerSession(params).finally(() => {
    if (inFlightCustomerRotations.get(inflightKey) === rotationPromise) {
      inFlightCustomerRotations.delete(inflightKey);
    }
  });
  inFlightCustomerRotations.set(inflightKey, rotationPromise);
  return rotationPromise;
}

async function executeRotateCustomerSession(params: {
  client: ApiClient;
  session: StoredSession;
  nowSec: number;
  keyring?: SessionKeyring;
  isProd: boolean;
}): Promise<RotateCustomerSessionResult> {
  const rexp = params.session.rexp ?? params.nowSec + DEFAULT_REFRESH_TTL_SECONDS;
  if (rexp <= params.nowSec) {
    return {
      ok: false,
      clearCookie: true,
      status: 401,
      code: "SESSION_EXPIRED",
      message: "Your session has expired. Please sign in again.",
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
      await bestEffortRevoke(params.client, rotated.access_token, rotated.refresh_token);
      return {
        ok: false,
        clearCookie: true,
        status: 401,
        code: "SESSION_EXPIRED",
        message: "Your session has expired. Please sign in again.",
      };
    }

    let verified: { user: AuthenticatedUser; profile: CustomerProfileResponse };
    try {
      verified = await verifyCustomerIdentity(params.client, rotated.access_token);
    } catch (verifyErr) {
      await bestEffortRevoke(params.client, rotated.access_token, rotated.refresh_token);
      if (verifyErr instanceof ApiClientError && verifyErr.status === 404) {
        return {
          ok: false,
          clearCookie: true,
          status: 403,
          code: "CUSTOMER_PROFILE_REQUIRED",
          message: "Customer shopping profile is required for cart access.",
        };
      }
      throw verifyErr;
    }

    const boundedAccessExp = Math.min(params.nowSec + rotated.expires_in, rexp);
    const cookieHeader = buildActiveCustomerCookie({
      session: {
        at: rotated.access_token,
        rt: rotated.refresh_token,
        exp: boundedAccessExp,
        rexp,
      },
      maxAgeSeconds: remainingRefreshSeconds,
      keyring: params.keyring,
      isProd: params.isProd,
    });

    return {
      ok: true,
      user: verified.user,
      profile: verified.profile,
      accessToken: rotated.access_token,
      cookieHeader,
    };
  } catch (error) {
    if (error instanceof ApiClientError && (error.status === 401 || error.status === 403)) {
      return {
        ok: false,
        clearCookie: true,
        status: 401,
        code: error.code || "SESSION_EXPIRED",
        message: "Your session has expired. Please sign in again.",
      };
    }
    return {
      ok: false,
      clearCookie: false,
      status: 503,
      code: "AUTH_SERVICE_UNAVAILABLE",
      message: "Unable to verify session right now.",
    };
  }
}

export async function handleCustomerLoginPost(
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
    return jsonError(400, "INVALID_REQUEST", "Please enter both your email and password.");
  }

  if (
    typeof rawBody !== "object" ||
    rawBody === null ||
    typeof (rawBody as Record<string, unknown>).email !== "string" ||
    typeof (rawBody as Record<string, unknown>).password !== "string"
  ) {
    return jsonError(400, "INVALID_REQUEST", "Please enter both your email and password.");
  }

  const email = (rawBody as { email: string }).email.trim();
  const password = (rawBody as { password: string }).password;
  if (!email || !password) {
    return jsonError(400, "INVALID_REQUEST", "Please enter both your email and password.");
  }

  const apiBaseUrl = (deps.apiBaseUrl ?? getServerApiBaseUrl()).replace(/\/+$/, "");
  const fetchImpl = deps.fetch ?? globalThis.fetch;
  const client = createApiClient({
    baseUrl: apiBaseUrl,
    fetch: fetchImpl,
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

    let verified: { user: AuthenticatedUser; profile: CustomerProfileResponse };
    try {
      verified = await verifyCustomerIdentity(client, tokens.access_token);
    } catch (verifyError) {
      await bestEffortRevoke(client, tokens.access_token, tokens.refresh_token);
      if (verifyError instanceof ApiClientError && verifyError.status === 404) {
        return jsonError(
          403,
          "CUSTOMER_PROFILE_REQUIRED",
          "Customer shopping profile is required. Use the Admin Portal for staff-only accounts.",
          { "Cache-Control": "no-store" },
        );
      }
      throw verifyError;
    }

    const isProd = deps.isProduction ?? isProductionRuntime();
    const nowSec = Math.floor((deps.nowMs ?? Date.now()) / 1000);
    const cookieHeader = buildActiveCustomerCookie({
      session: {
        at: tokens.access_token,
        rt: tokens.refresh_token,
        exp: nowSec + tokens.expires_in,
        rexp: nowSec + DEFAULT_REFRESH_TTL_SECONDS,
      },
      maxAgeSeconds: DEFAULT_REFRESH_TTL_SECONDS,
      keyring: deps.keyring,
      isProd,
    });

    return Response.json(
      { authenticated: true, user: verified.user, profile: verified.profile },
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
      if (error.status === 401) {
        if (error.code === "INACTIVE_ACCOUNT") {
          return jsonError(401, error.code, error.message);
        }
        return jsonError(401, error.code, "Invalid email or password.");
      }
      if (error.status === 429) {
        return jsonError(
          429,
          error.code,
          "Too many sign-in attempts. Please wait a few minutes and try again.",
        );
      }
      if (error.status === 0 || error.status >= 500) {
        return jsonError(
          503,
          "AUTH_SERVICE_UNAVAILABLE",
          "Authentication service is temporarily unavailable.",
        );
      }
      return jsonError(error.status, error.code, error.message, undefined, error.details);
    }
    return jsonError(
      503,
      "AUTH_SERVICE_UNAVAILABLE",
      "Authentication service is temporarily unavailable.",
    );
  }
}

export async function handleCustomerRegisterPost(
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
    return jsonError(400, "INVALID_REQUEST", "Invalid registration request body.");
  }

  if (typeof rawBody !== "object" || rawBody === null) {
    return jsonError(400, "INVALID_REQUEST", "Invalid registration payload.");
  }

  const record = rawBody as Record<string, unknown>;
  const email = typeof record.email === "string" ? record.email.trim() : "";
  const password = typeof record.password === "string" ? record.password : "";
  const firstName = typeof record.first_name === "string" ? record.first_name.trim() : "";
  const lastName = typeof record.last_name === "string" ? record.last_name.trim() : "";
  const phone = typeof record.phone === "string" ? record.phone.trim() : "";
  const rawSubPref = record.default_substitution_pref;
  if (
    rawSubPref !== undefined &&
    rawSubPref !== "ALLOW_SIMILAR" &&
    rawSubPref !== "REFUND"
  ) {
    return jsonError(422, "INVALID_SUBSTITUTION_PREF", "Unsupported substitution preference.");
  }
  const subPref: SubstitutionPreference = rawSubPref === "REFUND" ? "REFUND" : "ALLOW_SIMILAR";
  const marketingOptIn = record.marketing_opt_in === true;

  if (!email || !password || !firstName || !lastName || !phone) {
    return jsonError(
      400,
      "INVALID_REQUEST",
      "Email, password, first name, last name, and phone are required.",
    );
  }

  if (password.length < 10 || password.length > 128) {
    return jsonError(422, "VALIDATION_ERROR", "Password must be between 10 and 128 characters.");
  }

  const phoneCheck = normalizeAndValidatePhone(phone);
  if (!phoneCheck.ok) {
    return jsonError(422, "VALIDATION_ERROR", phoneCheck.message);
  }

  const apiBaseUrl = (deps.apiBaseUrl ?? getServerApiBaseUrl()).replace(/\/+$/, "");
  const fetchImpl = deps.fetch ?? globalThis.fetch;
  const client = createApiClient({
    baseUrl: apiBaseUrl,
    fetch: fetchImpl,
  });

  const forwardedHeaders = extractForwardedClientHeaders(request, {
    trustProxyHeaders: deps.trustProxyHeaders,
    trustedProxyHosts: deps.trustedProxyHosts,
  });

  try {
    const registered = await unwrapApiResult(
      client.POST("/api/v1/auth/register", {
        body: {
          email,
          password,
          first_name: firstName,
          last_name: lastName,
          phone: phoneCheck.normalized,
          default_substitution_pref: subPref,
          marketing_opt_in: marketingOptIn,
        },
        ...(Object.keys(forwardedHeaders).length > 0 ? { headers: forwardedHeaders } : {}),
      }),
    );

    let profile: CustomerProfileResponse | null = null;
    try {
      profile = await unwrapApiResult(
        client.GET("/api/v1/customers/me", {
          headers: { Authorization: `Bearer ${registered.access_token}` },
        }),
      );
    } catch {
      profile = null;
    }

    const isProd = deps.isProduction ?? isProductionRuntime();
    const nowSec = Math.floor((deps.nowMs ?? Date.now()) / 1000);
    const cookieHeader = buildActiveCustomerCookie({
      session: {
        at: registered.access_token,
        rt: registered.refresh_token,
        exp: nowSec + registered.expires_in,
        rexp: nowSec + DEFAULT_REFRESH_TTL_SECONDS,
      },
      maxAgeSeconds: DEFAULT_REFRESH_TTL_SECONDS,
      keyring: deps.keyring,
      isProd,
    });

    return Response.json(
      { authenticated: true, user: registered.user, profile },
      {
        status: 201,
        headers: {
          "Set-Cookie": cookieHeader,
          "Cache-Control": "no-store",
        },
      },
    );
  } catch (error) {
    if (error instanceof ApiClientError) {
      if (error.status === 0 || error.status >= 500) {
        return jsonError(
          503,
          "AUTH_SERVICE_UNAVAILABLE",
          "Registration service is temporarily unavailable.",
        );
      }
      return jsonError(error.status, error.code, error.message, undefined, error.details);
    }
    return jsonError(
      503,
      "AUTH_SERVICE_UNAVAILABLE",
      "Registration service is temporarily unavailable.",
    );
  }
}

export async function handleCustomerMeGet(
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const isProd = deps.isProduction ?? isProductionRuntime();
  const clearCookie = buildClearedCustomerCookie(isProd);
  const nowSec = Math.floor((deps.nowMs ?? Date.now()) / 1000);
  const session = unsealSessionCookie(cookieValue, {
    keyring: deps.keyring,
    nowSeconds: nowSec,
  });

  if (!session) {
    return Response.json(
      { authenticated: false, user: null, profile: null },
      {
        status: 200,
        headers: {
          "Cache-Control": "no-store",
          ...(cookieValue ? { "Set-Cookie": clearCookie } : {}),
        },
      },
    );
  }

  const apiBaseUrl = (deps.apiBaseUrl ?? getServerApiBaseUrl()).replace(/\/+$/, "");
  const fetchImpl = deps.fetch ?? globalThis.fetch;
  const client = createApiClient({
    baseUrl: apiBaseUrl,
    fetch: fetchImpl,
  });

  if (!isAccessTokenExpired(session, nowSec)) {
    try {
      const verified = await verifyCustomerIdentity(client, session.at);
      return Response.json(
        { authenticated: true, user: verified.user, profile: verified.profile },
        { status: 200, headers: { "Cache-Control": "no-store" } },
      );
    } catch (error) {
      if (error instanceof ApiClientError && error.status === 404) {
        await bestEffortRevoke(client, session.at, session.rt);
        return Response.json(
          { authenticated: false, user: null, profile: null },
          {
            status: 200,
            headers: { "Set-Cookie": clearCookie, "Cache-Control": "no-store" },
          },
        );
      }
      if (!(error instanceof ApiClientError && error.status === 401)) {
        return jsonError(
          503,
          "AUTH_SERVICE_UNAVAILABLE",
          "Unable to reach the authentication service.",
          { "Cache-Control": "no-store" },
        );
      }
    }
  }

  const rotated = await rotateCustomerSession({
    client,
    apiBaseUrl,
    fetchImpl,
    session,
    nowSec,
    keyring: deps.keyring,
    isProd,
  });

  if (!rotated.ok) {
    if (rotated.clearCookie) {
      return Response.json(
        { authenticated: false, user: null, profile: null },
        {
          status: 200,
          headers: { "Set-Cookie": clearCookie, "Cache-Control": "no-store" },
        },
      );
    }
    return jsonError(rotated.status, rotated.code, rotated.message, {
      "Cache-Control": "no-store",
    });
  }

  return Response.json(
    { authenticated: true, user: rotated.user, profile: rotated.profile },
    {
      status: 200,
      headers: {
        "Set-Cookie": rotated.cookieHeader,
        "Cache-Control": "no-store",
      },
    },
  );
}

export async function handleCustomerLogoutPost(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }

  const isProd = deps.isProduction ?? isProductionRuntime();
  const clearCookie = buildClearedCustomerCookie(isProd);
  const nowSec = Math.floor((deps.nowMs ?? Date.now()) / 1000);
  const session = unsealSessionCookie(cookieValue, {
    keyring: deps.keyring,
    nowSeconds: nowSec,
  });

  if (!session) {
    return Response.json(
      { ok: true },
      { status: 200, headers: { "Set-Cookie": clearCookie, "Cache-Control": "no-store" } },
    );
  }

  const apiBaseUrl = (deps.apiBaseUrl ?? getServerApiBaseUrl()).replace(/\/+$/, "");
  const fetchImpl = deps.fetch ?? globalThis.fetch;
  const client = createApiClient({
    baseUrl: apiBaseUrl,
    fetch: fetchImpl,
  });

  if (!isAccessTokenExpired(session, nowSec)) {
    const directOutcome = await revokeCustomerOnBackend(client, session.at, session.rt);
    if (directOutcome === "revoked") {
      return Response.json(
        { ok: true },
        { status: 200, headers: { "Set-Cookie": clearCookie, "Cache-Control": "no-store" } },
      );
    }
    if (directOutcome === "unavailable") {
      return jsonError(
        503,
        "LOGOUT_FAILED",
        "Unable to sign out right now because the authentication service could not be reached.",
        { "Cache-Control": "no-store" },
      );
    }
  }

  try {
    const rotated = await unwrapApiResult(
      client.POST("/api/v1/auth/refresh", {
        body: { refresh_token: session.rt },
      }),
    );
    const rotatedOutcome = await revokeCustomerOnBackend(
      client,
      rotated.access_token,
      rotated.refresh_token,
    );
    if (rotatedOutcome === "unavailable") {
      const rexp = session.rexp ?? nowSec + DEFAULT_REFRESH_TTL_SECONDS;
      const remaining = Math.max(0, rexp - nowSec);
      const headers: HeadersInit = { "Cache-Control": "no-store" };
      if (remaining > 0) {
        headers["Set-Cookie"] = buildActiveCustomerCookie({
          session: {
            at: rotated.access_token,
            rt: rotated.refresh_token,
            exp: Math.min(nowSec + rotated.expires_in, rexp),
            rexp,
          },
          maxAgeSeconds: remaining,
          keyring: deps.keyring,
          isProd,
        });
      }
      return jsonError(
        503,
        "LOGOUT_FAILED",
        "Unable to sign out right now because the authentication service could not be reached.",
        headers,
      );
    }

    return Response.json(
      { ok: true },
      { status: 200, headers: { "Set-Cookie": clearCookie, "Cache-Control": "no-store" } },
    );
  } catch (error) {
    if (error instanceof ApiClientError && (error.status === 401 || error.status === 403)) {
      return Response.json(
        { ok: true },
        { status: 200, headers: { "Set-Cookie": clearCookie, "Cache-Control": "no-store" } },
      );
    }
    return jsonError(
      503,
      "LOGOUT_FAILED",
      "Unable to sign out right now because the authentication service could not be reached.",
      { "Cache-Control": "no-store" },
    );
  }
}

export async function withCustomerSession(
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
    _withCustomerSessionInner(cookieValue, deps, action),
  );
  const headers = attachCorrelationHeaders(response.headers, correlationId);
  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers,
  });
}

async function _withCustomerSessionInner(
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
  const clearCookie = buildClearedCustomerCookie(isProd);
  const nowSec = Math.floor((deps.nowMs ?? Date.now()) / 1000);
  const session = unsealSessionCookie(cookieValue, {
    keyring: deps.keyring,
    nowSeconds: nowSec,
  });

  if (!session) {
    return jsonError(401, "UNAUTHENTICATED", "Sign in required to manage your saved cart.", {
      ...(cookieValue ? { "Set-Cookie": clearCookie } : {}),
      "Cache-Control": "no-store",
    });
  }

  const apiBaseUrl = (deps.apiBaseUrl ?? getServerApiBaseUrl()).replace(/\/+$/, "");
  const fetchImpl = deps.fetch ?? globalThis.fetch;
  const client = createApiClient({ baseUrl: apiBaseUrl, fetch: fetchImpl });

  const finalizeWithCookie = (response: Response, cookieHeader: string) => {
    const headers = new Headers(response.headers);
    headers.append("Set-Cookie", cookieHeader);
    headers.set("Cache-Control", "no-store");
    return new Response(response.body, {
      status: response.status,
      statusText: response.statusText,
      headers,
    });
  };

  if (isAccessTokenExpired(session, nowSec)) {
    const rotated = await rotateCustomerSession({
      client,
      apiBaseUrl,
      fetchImpl,
      session,
      nowSec,
      keyring: deps.keyring,
      isProd,
    });
    if (!rotated.ok) {
      return jsonError(rotated.status, rotated.code, rotated.message, {
        ...(rotated.clearCookie ? { "Set-Cookie": clearCookie } : {}),
        "Cache-Control": "no-store",
      });
    }
    const response = await action({
      client,
      accessToken: rotated.accessToken,
      apiBaseUrl,
      fetchImpl,
    });
    return finalizeWithCookie(response, rotated.cookieHeader);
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

  const rotated = await rotateCustomerSession({
    client,
    apiBaseUrl,
    fetchImpl,
    session,
    nowSec,
    keyring: deps.keyring,
    isProd,
  });
  if (!rotated.ok) {
    return jsonError(rotated.status, rotated.code, rotated.message, {
      ...(rotated.clearCookie ? { "Set-Cookie": clearCookie } : {}),
      "Cache-Control": "no-store",
    });
  }

  const retriedResponse = await action({
    client,
    accessToken: rotated.accessToken,
    apiBaseUrl,
    fetchImpl,
  });
  return finalizeWithCookie(retriedResponse, rotated.cookieHeader);
}
