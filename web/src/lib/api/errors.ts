export interface BackendErrorEnvelope {
  error: {
    code: string;
    message: string;
    details?: Record<string, unknown> | null;
    request_id?: string | null;
  };
}

interface FastApiValidationBody {
  detail: unknown[];
}

export class ApiClientError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: Record<string, unknown> | unknown[] | null;
  readonly requestId: string | null;

  constructor(params: {
    message: string;
    status: number;
    code: string;
    details?: Record<string, unknown> | unknown[] | null;
    requestId?: string | null;
    cause?: unknown;
  }) {
    super(params.message, params.cause !== undefined ? { cause: params.cause } : undefined);
    this.name = "ApiClientError";
    this.status = params.status;
    this.code = params.code;
    this.details = params.details ?? null;
    this.requestId = params.requestId ?? null;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isBackendErrorEnvelope(value: unknown): value is BackendErrorEnvelope {
  if (!isRecord(value) || !isRecord(value.error)) {
    return false;
  }
  return typeof value.error.code === "string" && typeof value.error.message === "string";
}

function isFastApiValidationBody(value: unknown): value is FastApiValidationBody {
  return isRecord(value) && Array.isArray(value.detail);
}

function formatFastApiDetailSummary(detail: unknown[]): string {
  const parts: string[] = [];
  for (const item of detail) {
    if (!isRecord(item) || typeof item.msg !== "string") {
      continue;
    }
    const cleanMsg = item.msg.replace(/^Value error,\s*/i, "").trim();
    const rawLoc = Array.isArray(item.loc)
      ? item.loc.map((seg) => String(seg)).filter((seg) => !["body", "query", "path"].includes(seg))
      : [];
    const fieldName = rawLoc.length > 0 ? rawLoc[rawLoc.length - 1]!.replace(/_/g, " ") : "";
    if (fieldName && !cleanMsg.toLowerCase().includes(fieldName.toLowerCase())) {
      parts.push(`${fieldName}: ${cleanMsg}`);
    } else {
      parts.push(cleanMsg);
    }
    if (parts.length >= 3) {
      break;
    }
  }
  return parts.length > 0 ? parts.join("; ") : "Request validation failed.";
}

export function toApiClientError(params: {
  status?: number;
  errorBody?: unknown;
  responseHeaders?: Headers;
  cause?: unknown;
}): ApiClientError {
  const status = params.status ?? 0;
  const headerRequestId = params.responseHeaders?.get("X-Request-ID") ?? null;

  if (status === 0) {
    return new ApiClientError({
      status: 0,
      code: "NETWORK_ERROR",
      message: "Unable to reach the backend API.",
      requestId: headerRequestId,
      cause: params.cause,
    });
  }

  if (isBackendErrorEnvelope(params.errorBody)) {
    const { code, message, details, request_id } = params.errorBody.error;
    return new ApiClientError({
      status,
      code,
      message,
      details: details ?? null,
      requestId: request_id ?? headerRequestId,
      cause: params.cause,
    });
  }

  if (isFastApiValidationBody(params.errorBody)) {
    return new ApiClientError({
      status,
      code: "VALIDATION_ERROR",
      message: formatFastApiDetailSummary(params.errorBody.detail),
      details: params.errorBody.detail,
      requestId: headerRequestId,
      cause: params.cause,
    });
  }

  return new ApiClientError({
    status,
    code: "HTTP_ERROR",
    message: `Backend request failed with status ${status}.`,
    requestId: headerRequestId,
    cause: params.cause,
  });
}
