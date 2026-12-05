import { ApiClientError } from "@/lib/api/errors";

export function jsonBffError(
  status: number,
  code: string,
  message: string,
  details?: unknown,
): Response {
  return Response.json(
    {
      error: {
        code,
        message,
        ...(details !== undefined ? { details } : {}),
      },
    },
    { status, headers: { "Cache-Control": "no-store" } },
  );
}

export function mapBffApiError(error: ApiClientError, fallbackMessage: string): Response {
  const status = error.status === 0 ? 503 : error.status;
  return jsonBffError(
    status,
    error.code,
    error.status === 0 ? fallbackMessage : error.message,
    error.details ?? undefined,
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
