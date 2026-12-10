import { ApiClientError } from "@/lib/api/errors";
import { attachCorrelationHeaders, getActiveCorrelationId, logBffEvent } from "@/lib/observability";

export function jsonBffError(
  status: number,
  code: string,
  message: string,
  details?: unknown,
  requestId?: string | null,
): Response {
  const correlationId = requestId ?? getActiveCorrelationId();
  const headers = attachCorrelationHeaders({ "Cache-Control": "no-store" }, correlationId);
  return Response.json(
    {
      error: {
        code,
        message,
        ...(correlationId ? { request_id: correlationId } : {}),
        ...(details !== undefined ? { details } : {}),
      },
    },
    { status, headers },
  );
}

export function mapBffApiError(error: ApiClientError, fallbackMessage: string): Response {
  const status = error.status === 0 ? 503 : error.status;
  if (status >= 500) {
    logBffEvent("ERROR", "bff.upstream_api_error", {
      correlation_id: error.requestId ?? getActiveCorrelationId(),
      outcome: "error",
      status_code: status,
      error_code: error.code,
      error_type: error.name,
    });
  }
  return jsonBffError(
    status,
    error.code,
    error.status === 0 ? fallbackMessage : error.message,
    error.details ?? undefined,
    error.requestId,
  );
}

export type ParsedJsonObjectResult =
  | { ok: true; data: Record<string, unknown> }
  | { ok: false; response: Response };

export async function parseRequiredJsonObject(
  request: Request,
  invalidMessage = "Invalid JSON payload.",
): Promise<ParsedJsonObjectResult> {
  let rawBody: unknown;
  try {
    rawBody = await request.json();
  } catch {
    return { ok: false, response: jsonBffError(400, "INVALID_REQUEST", invalidMessage) };
  }
  if (typeof rawBody !== "object" || rawBody === null || Array.isArray(rawBody)) {
    return { ok: false, response: jsonBffError(400, "INVALID_REQUEST", invalidMessage) };
  }
  return { ok: true, data: rawBody as Record<string, unknown> };
}

export async function parseOptionalJsonObject(
  request: Request,
  invalidMessage = "Invalid JSON payload.",
): Promise<ParsedJsonObjectResult> {
  let rawText: string;
  try {
    rawText = await request.text();
  } catch {
    return { ok: false, response: jsonBffError(400, "INVALID_REQUEST", invalidMessage) };
  }
  if (!rawText.trim()) {
    return { ok: true, data: {} };
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(rawText);
  } catch {
    return { ok: false, response: jsonBffError(400, "INVALID_REQUEST", invalidMessage) };
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
    return { ok: false, response: jsonBffError(400, "INVALID_REQUEST", invalidMessage) };
  }
  return { ok: true, data: parsed as Record<string, unknown> };
}
