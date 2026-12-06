import { getServerApiBaseUrl } from "@/lib/env";

const NO_STORE_HEADERS = { "Cache-Control": "no-store" } as const;
const DEEP_CHECK_TIMEOUT_MS = 3000;

function isProductionRuntime(): boolean {
  const appEnv = process.env.APP_ENV?.trim() || process.env.NEXT_PUBLIC_APP_ENV?.trim();
  return process.env.NODE_ENV === "production" || appEnv === "production";
}

export async function handleHealthGet(
  request: Request,
  fetchImpl: typeof fetch = fetch,
): Promise<Response> {
  const url = new URL(request.url);
  const deepParam = url.searchParams.get("deep")?.trim().toLowerCase();
  const isDeepCheck = deepParam === "true" || deepParam === "1";

  if (!isDeepCheck) {
    return Response.json(
      {
        status: "ok",
        service: "grocery-store-web",
      },
      { status: 200, headers: NO_STORE_HEADERS },
    );
  }

  let backendUrl: string;
  try {
    backendUrl = `${getServerApiBaseUrl()}/health/ready`;
  } catch (error) {
    return Response.json(
      {
        status: "degraded",
        service: "grocery-store-web",
        backend: {
          status: "misconfigured",
          error: error instanceof Error ? error.message : "Invalid API base URL configuration.",
        },
      },
      { status: 503, headers: NO_STORE_HEADERS },
    );
  }

  try {
    const response = await fetchImpl(backendUrl, {
      method: "GET",
      cache: "no-store",
      signal: AbortSignal.timeout(DEEP_CHECK_TIMEOUT_MS),
    });

    let backendPayload: unknown = null;
    try {
      backendPayload = await response.json();
    } catch {
      backendPayload = null;
    }

    if (response.ok) {
      return Response.json(
        {
          status: "ok",
          service: "grocery-store-web",
          backend: backendPayload ?? { status: "ready" },
        },
        { status: 200, headers: NO_STORE_HEADERS },
      );
    }

    return Response.json(
      {
        status: "degraded",
        service: "grocery-store-web",
        backend: backendPayload ?? {
          status: "unready",
          httpStatus: response.status,
        },
      },
      { status: 503, headers: NO_STORE_HEADERS },
    );
  } catch (error) {
    return Response.json(
      {
        status: "degraded",
        service: "grocery-store-web",
        backend: {
          status: "unreachable",
          error: isProductionRuntime()
            ? "Backend readiness request failed."
            : error instanceof Error
              ? error.message
              : "Backend readiness request failed.",
        },
      },
      { status: 503, headers: NO_STORE_HEADERS },
    );
  }
}
