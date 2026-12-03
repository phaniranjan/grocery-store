import { cookies } from "next/headers";
import { createApiClient, unwrapApiResult } from "@/lib/api/client";
import { ApiClientError } from "@/lib/api/errors";
import { isAdminRole, type AuthenticatedUser } from "@/lib/auth/roles";
import { getSessionCookieName, unsealSessionCookie } from "@/lib/auth/session";
import { getServerApiBaseUrl } from "@/lib/env";

export type AdminSessionResult =
  | { status: "authenticated"; user: AuthenticatedUser }
  | { status: "forbidden"; user: AuthenticatedUser }
  | { status: "unauthenticated" }
  | { status: "error"; message: string };

export async function getAdminSessionUser(): Promise<AdminSessionResult> {
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  const session = unsealSessionCookie(rawCookie);

  if (!session) {
    return { status: "unauthenticated" };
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

    if (!isAdminRole(me.role)) {
      return { status: "forbidden", user: me };
    }

    return { status: "authenticated", user: me };
  } catch (error) {
    if (error instanceof ApiClientError && error.status === 401) {
      return { status: "unauthenticated" };
    }
    return {
      status: "error",
      message: "Unable to reach the authentication service right now.",
    };
  }
}
