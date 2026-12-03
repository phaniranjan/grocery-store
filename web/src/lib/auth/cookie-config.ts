export interface SessionCookieOptions {
  httpOnly: true;
  secure: boolean;
  sameSite: "lax";
  path: "/";
  maxAge: number;
}

export function isProductionRuntime(): boolean {
  if (process.env.NODE_ENV === "production") {
    return true;
  }
  const appEnv = process.env.APP_ENV?.trim() || process.env.NEXT_PUBLIC_APP_ENV?.trim();
  return appEnv === "production";
}

export function getSessionCookieName(
  isProduction: boolean = isProductionRuntime(),
): string {
  return isProduction ? "__Host-grocery_session" : "grocery_session";
}

export function getCustomerSessionCookieName(
  isProduction: boolean = isProductionRuntime(),
): string {
  return isProduction ? "__Host-grocery_customer_session" : "grocery_customer_session";
}

export function buildSessionCookieOptions(params: {
  maxAgeSeconds: number;
  isProduction?: boolean;
}): SessionCookieOptions {
  const isProd = params.isProduction ?? isProductionRuntime();
  return {
    httpOnly: true,
    secure: isProd,
    sameSite: "lax",
    path: "/",
    maxAge: Math.max(0, Math.floor(params.maxAgeSeconds)),
  };
}

export function serializeSetCookieHeader(
  name: string,
  value: string,
  options: SessionCookieOptions,
): string {
  const segments = [
    `${name}=${value}`,
    `Path=${options.path}`,
    `Max-Age=${options.maxAge}`,
    "HttpOnly",
    "SameSite=Lax",
  ];
  if (options.secure) {
    segments.push("Secure");
  }
  return segments.join("; ");
}
