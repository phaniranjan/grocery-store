import { createApiClient, unwrapApiResult, type ApiClient } from "@/lib/api/client";
import { ApiClientError } from "@/lib/api/errors";
import { validateSameOriginRequest } from "@/lib/auth/csrf";
import { isAdminRole } from "@/lib/auth/roles";
import {
  buildSessionCookieOptions,
  getSessionCookieName,
  isProductionRuntime,
  sealSessionCookie,
  serializeSetCookieHeader,
  unsealSessionCookie,
  type SessionKeyring,
} from "@/lib/auth/session";
import { getServerApiBaseUrl } from "@/lib/env";

export interface BffHandlerDeps {
  apiBaseUrl?: string;
  fetch?: typeof globalThis.fetch;
  keyring?: SessionKeyring;
  isProduction?: boolean;
  nowMs?: number;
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
    // Best-effort revocation; caller error response remains authoritative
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

  try {
    const tokens = await unwrapApiResult(
      client.POST("/api/v1/auth/login", {
        body: { email, password },
      }),
    );

    let me;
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

    if (!isAdminRole(me.role)) {
      await bestEffortRevokeTokens(client, tokens.access_token, tokens.refresh_token);
      return jsonError(
        403,
        "ADMIN_ROLE_REQUIRED",
        "Store Manager or Admin role is required to access the Admin Portal.",
      );
    }

    const nowSec = Math.floor((deps.nowMs ?? Date.now()) / 1000);
    const sealed = sealSessionCookie(
      {
        at: tokens.access_token,
        rt: tokens.refresh_token,
        exp: nowSec + tokens.expires_in,
      },
      { keyring: deps.keyring },
    );
    const isProd = deps.isProduction ?? isProductionRuntime();
    const cookieName = getSessionCookieName(isProd);
    const cookieHeader = serializeSetCookieHeader(
      cookieName,
      sealed,
      buildSessionCookieOptions({ maxAgeSeconds: tokens.expires_in, isProduction: isProd }),
    );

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
  const cookieName = getSessionCookieName(isProd);
  const clearCookieHeader = serializeSetCookieHeader(
    cookieName,
    "",
    buildSessionCookieOptions({ maxAgeSeconds: 0, isProduction: isProd }),
  );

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

  const client = createApiClient({
    baseUrl: deps.apiBaseUrl ?? getServerApiBaseUrl(),
    fetch: deps.fetch,
  });

  try {
    const me = await unwrapApiResult(
      client.GET("/api/v1/auth/me", {
        headers: {
          Authorization: `Bearer ${session.at}`,
        },
      }),
    );

    if (!isAdminRole(me.role)) {
      await bestEffortRevokeTokens(client, session.at, session.rt);
      return jsonError(
        403,
        "ADMIN_ROLE_REQUIRED",
        "Store Manager or Admin role is required to access the Admin Portal.",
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
      return jsonError(401, "UNAUTHENTICATED", "Session is no longer valid.", {
        "Set-Cookie": clearCookieHeader,
        "Cache-Control": "no-store",
      });
    }
    return jsonError(
      503,
      "AUTH_SERVICE_UNAVAILABLE",
      "Unable to verify authenticated session.",
      { "Cache-Control": "no-store" },
    );
  }
}
