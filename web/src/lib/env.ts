const DEFAULT_LOCAL_API_BASE_URL = "http://localhost:8000";

export function resolveApiBaseUrl(
  rawValue?: string,
  appEnv: string | undefined =
    process.env.NEXT_PUBLIC_APP_ENV?.trim() || process.env.NODE_ENV,
): string {
  const candidate = rawValue?.trim();

  if (!candidate) {
    if (appEnv === "production") {
      throw new Error(
        "NEXT_PUBLIC_API_BASE_URL must be configured in production.",
      );
    }
    return DEFAULT_LOCAL_API_BASE_URL;
  }

  let parsed: URL;
  try {
    parsed = new URL(candidate);
  } catch {
    throw new Error(`Invalid NEXT_PUBLIC_API_BASE_URL: "${candidate}"`);
  }

  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error(
      `NEXT_PUBLIC_API_BASE_URL must use http or https protocol, received "${parsed.protocol}"`,
    );
  }

  return parsed.toString().replace(/\/+$/, "");
}

export function getApiBaseUrl(): string {
  return resolveApiBaseUrl(
    process.env.NEXT_PUBLIC_API_BASE_URL,
    process.env.NEXT_PUBLIC_APP_ENV?.trim() || process.env.NODE_ENV,
  );
}

export function getServerApiBaseUrl(): string {
  const configured =
    process.env.API_BASE_URL?.trim() || process.env.NEXT_PUBLIC_API_BASE_URL;
  const appEnv =
    process.env.APP_ENV?.trim() ||
    process.env.NEXT_PUBLIC_APP_ENV?.trim() ||
    process.env.NODE_ENV;
  return resolveApiBaseUrl(configured, appEnv);
}
