import { AsyncLocalStorage } from "node:async_hooks";
import { randomUUID } from "node:crypto";

export const CORRELATION_HEADER = "X-Correlation-ID";
export const REQUEST_ID_HEADER = "X-Request-ID";

const SAFE_CORRELATION_ID_RE = /^[A-Za-z0-9._:-]{1,128}$/;
const BEARER_OR_BASIC_RE = /\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+/gi;
const KV_SECRET_RE =
  /\b(password|passwd|secret|token|api_key|apikey|access_token|refresh_token|session|cookie|metrics_auth_token)\s*([=:])\s*([^\s,;"'&]+)/gi;
const EMAIL_RE = /\b[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b/g;

const SENSITIVE_KEYS = new Set([
  "authorization",
  "cookie",
  "set_cookie",
  "set-cookie",
  "password",
  "passwd",
  "secret",
  "token",
  "access_token",
  "refresh_token",
  "api_key",
  "apikey",
  "metrics_auth_token",
  "email",
  "to_email",
]);

const correlationStorage = new AsyncLocalStorage<string>();

export function isSafeCorrelationId(value: string | null | undefined): value is string {
  return typeof value === "string" && SAFE_CORRELATION_ID_RE.test(value);
}

export function resolveCorrelationId(
  source?: Request | Headers | string | null,
): string {
  if (typeof source === "string") {
    return isSafeCorrelationId(source) ? source : randomUUID();
  }
  const headers = source instanceof Request ? source.headers : source;
  const corr = headers?.get(CORRELATION_HEADER) ?? headers?.get("x-correlation-id");
  if (isSafeCorrelationId(corr)) {
    return corr;
  }
  const reqId = headers?.get(REQUEST_ID_HEADER) ?? headers?.get("x-request-id");
  if (isSafeCorrelationId(reqId)) {
    return reqId;
  }
  return randomUUID();
}

export function getActiveCorrelationId(): string | null {
  return correlationStorage.getStore() ?? null;
}

export async function runWithCorrelationContext<T>(
  source: Request | Headers | string,
  fn: () => Promise<T> | T,
): Promise<T> {
  const correlationId = resolveCorrelationId(source);
  return correlationStorage.run(correlationId, fn);
}

export function attachCorrelationHeaders(
  headers?: HeadersInit,
  correlationId?: string | null,
): Headers {
  const resolvedHeaders = new Headers(headers);
  const resolvedId = isSafeCorrelationId(correlationId)
    ? correlationId
    : getActiveCorrelationId();
  if (resolvedId) {
    if (!resolvedHeaders.has(CORRELATION_HEADER)) {
      resolvedHeaders.set(CORRELATION_HEADER, resolvedId);
    }
    if (!resolvedHeaders.has(REQUEST_ID_HEADER)) {
      resolvedHeaders.set(REQUEST_ID_HEADER, resolvedId);
    }
  }
  return resolvedHeaders;
}

export function redactBffText(input: string): string {
  return input
    .replace(BEARER_OR_BASIC_RE, "$1 ***")
    .replace(KV_SECRET_RE, "$1$2***")
    .replace(EMAIL_RE, "***@$1");
}

function sanitizeBffDetailValue(key: string, value: unknown): unknown {
  if (SENSITIVE_KEYS.has(key.toLowerCase())) {
    return "***";
  }
  if (typeof value === "string") {
    return redactBffText(value);
  }
  if (Array.isArray(value)) {
    return value.map((item) =>
      typeof item === "string" ? redactBffText(item) : item,
    );
  }
  if (typeof value === "object" && value !== null) {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(value)) {
      out[k] = sanitizeBffDetailValue(k, v);
    }
    return out;
  }
  return value;
}

export type BffLogSeverity = "INFO" | "WARNING" | "ERROR";

export function logBffEvent(
  severity: BffLogSeverity,
  event: string,
  details: Record<string, unknown> = {},
): void {
  const environment =
    process.env.APP_ENV?.trim() ||
    process.env.NEXT_PUBLIC_APP_ENV?.trim() ||
    process.env.NODE_ENV ||
    "local";

  const payload: Record<string, unknown> = {
    timestamp: new Date().toISOString(),
    level: severity,
    severity,
    service: "grocery-store-web",
    component: "nextjs-bff",
    environment,
    message: redactBffText(event),
    correlation_id: getActiveCorrelationId(),
  };

  for (const [key, value] of Object.entries(details)) {
    payload[key] = sanitizeBffDetailValue(key, value);
  }

  const line = JSON.stringify(payload);
  if (severity === "ERROR") {
    console.error(line);
  } else if (severity === "WARNING") {
    console.warn(line);
  } else {
    console.info(line);
  }
}
