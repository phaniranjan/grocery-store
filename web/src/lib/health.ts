import { getServerApiBaseUrl } from "@/lib/env";
import {
  attachCorrelationHeaders,
  CORRELATION_HEADER,
  logBffEvent,
  REQUEST_ID_HEADER,
  resolveCorrelationId,
} from "@/lib/observability";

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
  const correlationId = resolveCorrelationId(request);
  const responseHeaders = {
    ...NO_STORE_HEADERS,
    [CORRELATION_HEADER]: correlationId,
    [REQUEST_ID_HEADER]: correlationId,
  };
  const url = new URL(request.url);
  const deepParam = url.searchParams.get("deep")?.trim().toLowerCase();
  const isDeepCheck = deepParam === "true" || deepParam === "1";

  if (!isDeepCheck) {
    return Response.json(
      {
        status: "ok",
        service: "grocery-store-web",
      },
      { status: 200, headers: responseHeaders },
    );
  }

  let backendUrl: string;
  try {
    backendUrl = `${getServerApiBaseUrl()}/health/ready`;
  } catch (error) {
    logBffEvent("ERROR", "bff.health.misconfigured", {
      correlation_id: correlationId,
      operation: "GET /api/health",
      outcome: "error",
      error_code: "HEALTH_MISCONFIGURED",
      error_type: error instanceof Error ? error.name : "Error",
    });
    return Response.json(
      {
        status: "degraded",
        service: "grocery-store-web",
        backend: {
          status: "misconfigured",
          error: error instanceof Error ? error.message : "Invalid API base URL configuration.",
        },
      },
      { status: 503, headers: responseHeaders },
    );
  }

  try {
    const response = await fetchImpl(backendUrl, {
      method: "GET",
      cache: "no-store",
      headers: attachCorrelationHeaders(undefined, correlationId),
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
        { status: 200, headers: responseHeaders },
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
      { status: 503, headers: responseHeaders },
    );
  } catch (error) {
    logBffEvent("WARNING", "bff.health.backend_unreachable", {
      correlation_id: correlationId,
      operation: "GET /api/health",
      outcome: "error",
      error_code: "BACKEND_UNREACHABLE",
      error_type: error instanceof Error ? error.name : "Error",
    });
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
      { status: 503, headers: responseHeaders },
    );
  }
}
