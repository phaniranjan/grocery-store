import { isIP } from "node:net";

export interface SameOriginOptions {
  /** Comma-separated canonical app origins (e.g. "https://shop.grocerystore.ie"). */
  canonicalOrigins?: string;
  /** Opt in to forwarded proxy headers only when paired with `trustedProxyHosts`. */
  trustProxyHeaders?: boolean;
  /** Comma-separated allowlist of trusted proxy hostnames/hosts (e.g. "shop.grocerystore.ie"). */
  trustedProxyHosts?: string;
}

function parseStrictOrigin(rawOrigin: string): string | null {
  const trimmed = rawOrigin.trim();
  if (!trimmed || trimmed === "null" || trimmed.endsWith("/")) {
    return null;
  }

  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return null;
  }

  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    return null;
  }

  if (
    parsed.username !== "" ||
    parsed.password !== "" ||
    parsed.pathname !== "/" ||
    parsed.search !== "" ||
    parsed.hash !== ""
  ) {
    return null;
  }

  return parsed.origin;
}

function normalizeHostToken(rawHost: string | null): string | null {
  if (!rawHost) {
    return null;
  }
  const trimmed = rawHost.trim();
  // Reject multi-value forwarded hosts, whitespace, paths, or userinfo injection.
  if (!trimmed || /[\s,@/?#\\]/.test(trimmed)) {
    return null;
  }

  try {
    const parsed = new URL(`https://${trimmed}`);
    if (
      parsed.username !== "" ||
      parsed.password !== "" ||
      parsed.pathname !== "/" ||
      parsed.search !== "" ||
      parsed.hash !== ""
    ) {
      return null;
    }
    return parsed.host.toLowerCase();
  } catch {
    return null;
  }
}

function parseCanonicalOrigins(rawValue: string): Set<string> | null {
  const entries = rawValue
    .split(",")
    .map((part) => part.trim())
    .filter(Boolean);

  if (entries.length === 0) {
    return null;
  }

  const origins = new Set<string>();
  for (const entry of entries) {
    const parsed = parseStrictOrigin(entry.replace(/\/+$/, ""));
    if (!parsed) {
      // Fail closed if APP_ORIGIN is explicitly configured with an invalid entry.
      return new Set();
    }
    origins.add(parsed);
  }

  return origins;
}

function parseTrustedProxyHosts(rawValue: string | undefined): Set<string> {
  if (!rawValue) {
    return new Set();
  }
  const hosts = new Set<string>();
  for (const part of rawValue.split(",")) {
    const normalized = normalizeHostToken(part);
    if (normalized) {
      hosts.add(normalized);
    }
  }
  return hosts;
}

function normalizeForwardedProto(rawProto: string | null): "http" | "https" | null {
  if (!rawProto) {
    return null;
  }
  const normalized = rawProto.trim().toLowerCase();
  // Reject multi-value or non-HTTP(S) schemes.
  if (normalized === "http" || normalized === "https") {
    return normalized;
  }
  return null;
}

function resolveExpectedOrigins(request: Request, options: SameOriginOptions = {}): Set<string> {
  const configuredCanonical =
    options.canonicalOrigins !== undefined
      ? options.canonicalOrigins
      : process.env.APP_ORIGIN?.trim() || process.env.NEXT_PUBLIC_APP_ORIGIN?.trim() || "";

  if (configuredCanonical) {
    return parseCanonicalOrigins(configuredCanonical) ?? new Set();
  }

  let requestUrl: URL;
  try {
    requestUrl = new URL(request.url);
  } catch {
    return new Set();
  }

  if (requestUrl.protocol !== "http:" && requestUrl.protocol !== "https:") {
    return new Set();
  }

  const requestProto = requestUrl.protocol === "https:" ? "https" : "http";
  const trustProxy =
    options.trustProxyHeaders !== undefined
      ? options.trustProxyHeaders
      : process.env.CSRF_TRUST_PROXY?.trim() === "true" ||
        process.env.TRUST_PROXY_HEADERS?.trim() === "true";

  if (trustProxy) {
    const rawTrustedHosts =
      options.trustedProxyHosts !== undefined
        ? options.trustedProxyHosts
        : process.env.CSRF_TRUSTED_HOSTS?.trim() || process.env.TRUSTED_PROXY_HOSTS?.trim();
    const trustedHosts = parseTrustedProxyHosts(rawTrustedHosts);

    // Fail closed when proxy trust is enabled without an explicit host allowlist.
    if (trustedHosts.size === 0) {
      return new Set();
    }

    const rawForwardedHost = request.headers.get("x-forwarded-host");
    const candidateHost = rawForwardedHost
      ? normalizeHostToken(rawForwardedHost)
      : normalizeHostToken(request.headers.get("host"));

    if (!candidateHost || !trustedHosts.has(candidateHost)) {
      return new Set();
    }

    const rawForwardedProto = request.headers.get("x-forwarded-proto");
    const proto = rawForwardedProto
      ? normalizeForwardedProto(rawForwardedProto)
      : requestProto;

    if (!proto) {
      return new Set();
    }

    try {
      return new Set([new URL(`${proto}://${candidateHost}`).origin]);
    } catch {
      return new Set();
    }
  }

  // Default (untrusted proxy headers): never honor x-forwarded-host or x-forwarded-proto.
  const hostHeader = request.headers.get("host");
  if (hostHeader !== null) {
    const normalizedHost = normalizeHostToken(hostHeader);
    if (!normalizedHost) {
      return new Set();
    }
    try {
      return new Set([new URL(`${requestProto}://${normalizedHost}`).origin]);
    } catch {
      return new Set();
    }
  }

  return new Set([requestUrl.origin]);
}

export function validateSameOriginRequest(
  request: Request,
  options: SameOriginOptions = {},
): boolean {
  const rawOrigin = request.headers.get("origin");
  if (!rawOrigin) {
    return false;
  }

  const parsedOrigin = parseStrictOrigin(rawOrigin);
  if (!parsedOrigin) {
    return false;
  }

  const expectedOrigins = resolveExpectedOrigins(request, options);
  if (expectedOrigins.size === 0) {
    return false;
  }

  return expectedOrigins.has(parsedOrigin);
}

export interface ForwardedClientOptions {
  trustProxyHeaders?: boolean;
  trustedProxyHosts?: string;
}

export function extractForwardedClientHeaders(
  request: Request,
  options: ForwardedClientOptions = {},
): Record<string, string> {
  const trustProxy =
    options.trustProxyHeaders !== undefined
      ? options.trustProxyHeaders
      : process.env.CSRF_TRUST_PROXY?.trim() === "true" ||
        process.env.TRUST_PROXY_HEADERS?.trim() === "true";
  if (!trustProxy) {
    return {};
  }

  const rawTrustedHosts =
    options.trustedProxyHosts !== undefined
      ? options.trustedProxyHosts
      : process.env.CSRF_TRUSTED_HOSTS?.trim() || process.env.TRUSTED_PROXY_HOSTS?.trim();
  const trustedHosts = parseTrustedProxyHosts(rawTrustedHosts);
  if (trustedHosts.size === 0) {
    return {};
  }

  const requestHost =
    normalizeHostToken(request.headers.get("x-forwarded-host")) ||
    normalizeHostToken(request.headers.get("host"));
  if (!requestHost || !trustedHosts.has(requestHost)) {
    return {};
  }

  const headers: Record<string, string> = {};
  const rawXff = request.headers.get("x-forwarded-for");
  if (rawXff) {
    const validHops = rawXff
      .split(",")
      .map((part) => part.trim())
      .filter((hop) => hop.length > 0 && isIP(hop) !== 0)
      .slice(-10);
    if (validHops.length > 0) {
      headers["X-Forwarded-For"] = validHops.join(", ");
    }
  }

  const rawRealIp = request.headers.get("x-real-ip")?.trim();
  if (rawRealIp && isIP(rawRealIp) !== 0) {
    headers["X-Real-IP"] = rawRealIp;
  }

  return headers;
}
