import { cookies } from "next/headers";
import { createApiClient, unwrapApiResult } from "@/lib/api/client";
import { ApiClientError } from "@/lib/api/errors";
import { isStaffPortalRole, type AuthenticatedUser, type UserRole } from "@/lib/auth/roles";
import {
  getSessionCookieName,
  isAccessTokenExpired,
  unsealSessionCookie,
} from "@/lib/auth/session";
import { getServerApiBaseUrl } from "@/lib/env";

export type AdminSessionResult =
  | { status: "authenticated"; user: AuthenticatedUser }
  | { status: "needs_refresh" }
  | { status: "forbidden"; user: AuthenticatedUser; reason?: "not_staff" | "insufficient_role" }
  | { status: "unauthenticated" }
  | { status: "error"; message: string };

export async function getAdminSessionUser(options?: {
  allowedRoles?: ReadonlySet<UserRole>;
}): Promise<AdminSessionResult> {
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  const session = unsealSessionCookie(rawCookie);

  if (!session) {
    return { status: "unauthenticated" };
  }

  if (isAccessTokenExpired(session)) {
    // Do not rotate single-use refresh tokens in a read-only Server Component;
    // defer rotation to the client-triggered /api/auth/refresh BFF route.
    return { status: "needs_refresh" };
  }

  const client = createApiClient({ baseUrl: getServerApiBaseUrl() });

  try {
    const me = await unwrapApiResult(
      client.GET("/api/v1/auth/me", {
        headers: {
          Authorization: `Bearer ${session.at}`,
        },
      }),
    );

    if (!isStaffPortalRole(me.role)) {
      return { status: "forbidden", user: me, reason: "not_staff" };
    }

    if (options?.allowedRoles && !options.allowedRoles.has(me.role)) {
      return { status: "forbidden", user: me, reason: "insufficient_role" };
    }

    return { status: "authenticated", user: me };
  } catch (error) {
    if (error instanceof ApiClientError && error.status === 401) {
      return { status: "needs_refresh" };
    }
    return {
      status: "error",
      message: "Unable to reach the authentication service right now.",
    };
  }
}
