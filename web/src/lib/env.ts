const DEFAULT_LOCAL_API_BASE_URL = "http://localhost:8000";

export function resolveApiBaseUrl(
  rawValue?: string,
  appEnv: string | undefined =
    process.env.NEXT_PUBLIC_APP_ENV?.trim() || process.env.NODE_ENV,
  options: { allowHttpInProduction?: boolean } = {},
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

  if (
    appEnv === "production" &&
    !options.allowHttpInProduction &&
    parsed.protocol !== "https:"
  ) {
    throw new Error(
      `NEXT_PUBLIC_API_BASE_URL must use https in production, received "${candidate}"`,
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
  const serverOverride = process.env.API_BASE_URL?.trim();
  const configured = serverOverride || process.env.NEXT_PUBLIC_API_BASE_URL;
  const appEnv =
    process.env.APP_ENV?.trim() ||
    process.env.NEXT_PUBLIC_APP_ENV?.trim() ||
    process.env.NODE_ENV;
  return resolveApiBaseUrl(configured, appEnv, {
    allowHttpInProduction: Boolean(serverOverride),
  });
}

export function resolveCanonicalAppOrigins(
  rawValue?: string,
  appEnv: string | undefined =
    process.env.APP_ENV?.trim() ||
    process.env.NEXT_PUBLIC_APP_ENV?.trim() ||
    process.env.NODE_ENV,
): string[] {
  const candidate = rawValue?.trim();
  if (!candidate) {
    if (appEnv === "production") {
      throw new Error("APP_ORIGIN must be configured in production.");
    }
    return [];
  }

  const origins: string[] = [];
  for (const part of candidate.split(",")) {
    const entry = part.trim().replace(/\/+$/, "");
    if (!entry) {
      continue;
    }
    let parsed: URL;
    try {
      parsed = new URL(entry);
    } catch {
      throw new Error(`Invalid APP_ORIGIN entry: "${entry}"`);
    }
    if (
      (parsed.protocol !== "http:" && parsed.protocol !== "https:") ||
      parsed.pathname !== "/" ||
      parsed.search !== "" ||
      parsed.hash !== "" ||
      parsed.username !== "" ||
      parsed.password !== ""
    ) {
      throw new Error(`APP_ORIGIN must be a canonical origin without path/query: "${entry}"`);
    }
    if (appEnv === "production" && parsed.protocol !== "https:") {
      throw new Error(`APP_ORIGIN must use https in production, received "${entry}"`);
    }
    if (!origins.includes(parsed.origin)) {
      origins.push(parsed.origin);
    }
  }
  return origins;
}

export function resolveAllowedImageOrigins(
  rawValue?: string,
  appEnv: string | undefined =
    process.env.NEXT_PUBLIC_APP_ENV?.trim() || process.env.NODE_ENV,
): string[] {
  const candidate = rawValue?.trim();
  if (!candidate) {
    return [];
  }

  const origins = new Set<string>();
  for (const part of candidate.split(",")) {
    const entry = part.trim();
    if (!entry) {
      continue;
    }

    let parsed: URL;
    try {
      parsed = new URL(entry);
    } catch {
      throw new Error(`Invalid NEXT_PUBLIC_ALLOWED_IMAGE_ORIGINS entry: "${entry}"`);
    }

    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
      throw new Error(
        `NEXT_PUBLIC_ALLOWED_IMAGE_ORIGINS entries must use http or https protocol, received "${parsed.protocol}"`,
      );
    }

    if (appEnv === "production" && parsed.protocol !== "https:") {
      throw new Error(
        `NEXT_PUBLIC_ALLOWED_IMAGE_ORIGINS must use https in production, received "${entry}"`,
      );
    }

    origins.add(parsed.origin);
  }

  return Array.from(origins);
}

export function getAllowedImageOrigins(): string[] {
  return resolveAllowedImageOrigins(
    process.env.NEXT_PUBLIC_ALLOWED_IMAGE_ORIGINS,
    process.env.NEXT_PUBLIC_APP_ENV?.trim() || process.env.NODE_ENV,
  );
}
