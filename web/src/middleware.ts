import { NextResponse, type NextRequest } from "next/server";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import { getAllowedImageOrigins, getApiBaseUrl } from "@/lib/env";

export function buildNonceCspHeader(nonce: string): string {
  const isDev = process.env.NODE_ENV === "development";
  const scriptSrc = [
    "'self'",
    `'nonce-${nonce}'`,
    "'strict-dynamic'",
    ...(isDev ? ["'unsafe-eval'"] : []),
    "https://js.stripe.com",
  ].join(" ");
  let allowedImageOrigins: string[] = [];
  try {
    allowedImageOrigins = getAllowedImageOrigins();
  } catch {
    allowedImageOrigins = [];
  }
  const imgSrc = ["'self'", "data:", "blob:", ...allowedImageOrigins].join(" ");
  let apiOrigin = "";
  try {
    apiOrigin = new URL(getApiBaseUrl()).origin;
  } catch {
    apiOrigin = "";
  }
  const connectSrc = [
    "'self'",
    ...(apiOrigin ? [apiOrigin] : []),
    "https://api.stripe.com",
  ].join(" ");

  return [
    "default-src 'self'",
    `script-src ${scriptSrc}`,
    "style-src 'self' 'unsafe-inline'",
    `img-src ${imgSrc}`,
    "font-src 'self' data:",
    `connect-src ${connectSrc}`,
    "frame-src https://js.stripe.com https://hooks.stripe.com",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ].join("; ");
}

function applySecurityHeaders(response: NextResponse, cspValue: string): NextResponse {
  const appEnv =
    process.env.APP_ENV?.trim() || process.env.NEXT_PUBLIC_APP_ENV?.trim() || process.env.NODE_ENV;
  response.headers.set("Content-Security-Policy", cspValue);
  response.headers.set("X-Frame-Options", "DENY");
  response.headers.set("X-Content-Type-Options", "nosniff");
  response.headers.set("Referrer-Policy", "strict-origin-when-cross-origin");
  response.headers.set("Permissions-Policy", "camera=(), microphone=(), geolocation=()");
  if (appEnv === "production") {
    response.headers.set(
      "Strict-Transport-Security",
      "max-age=31536000; includeSubDomains",
    );
  }
  return response;
}

export function middleware(request: NextRequest): NextResponse {
  const { pathname, search } = request.nextUrl;
  if (
    (pathname === "/admin" || pathname.startsWith("/admin/")) &&
    pathname !== "/admin/login"
  ) {
    const hasSessionCookie = request.cookies.has(getSessionCookieName());
    if (!hasSessionCookie) {
      const loginUrl = new URL("/admin/login", request.url);
      if (pathname !== "/admin" || search) {
        loginUrl.searchParams.set("next", `${pathname}${search}`);
      }
      return NextResponse.redirect(loginUrl);
    }
  }

  const nonce = btoa(crypto.randomUUID());
  const cspValue = buildNonceCspHeader(nonce);
  const requestHeaders = new Headers(request.headers);
  requestHeaders.set("x-nonce", nonce);
  requestHeaders.set("Content-Security-Policy", cspValue);

  const response = NextResponse.next({
    request: {
      headers: requestHeaders,
    },
  });
  return applySecurityHeaders(response, cspValue);
}

export const config = {
  matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"],
};
