import type { NextConfig } from "next";
import type { RemotePattern } from "next/dist/shared/lib/image-config";
import { getAllowedImageOrigins, getApiBaseUrl } from "./src/lib/env";

const allowedImageOrigins = getAllowedImageOrigins();
const remotePatterns: RemotePattern[] = allowedImageOrigins.map((origin) => {
  const parsed = new URL(origin);
  const protocol = parsed.protocol === "http:" ? "http" : "https";
  return {
    protocol,
    hostname: parsed.hostname,
    ...(parsed.port ? { port: parsed.port } : {}),
  };
});

function buildContentSecurityPolicy(): string {
  const isDev = process.env.NODE_ENV === "development";
  const scriptSrc = [
    "'self'",
    "'unsafe-inline'",
    ...(isDev ? ["'unsafe-eval'"] : []),
    "https://js.stripe.com",
  ].join(" ");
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

const nextConfig: NextConfig = {
  reactStrictMode: true,
  images: {
    remotePatterns,
  },
  async headers() {
    const appEnv =
      process.env.APP_ENV?.trim() || process.env.NEXT_PUBLIC_APP_ENV?.trim() || process.env.NODE_ENV;
    const baseHeaders = [
      { key: "Content-Security-Policy", value: buildContentSecurityPolicy() },
      { key: "X-Frame-Options", value: "DENY" },
      { key: "X-Content-Type-Options", value: "nosniff" },
      { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
      { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
    ];
    if (appEnv === "production") {
      baseHeaders.push({
        key: "Strict-Transport-Security",
        value: "max-age=31536000; includeSubDomains",
      });
    }
    return [
      {
        source: "/:path*",
        headers: baseHeaders,
      },
    ];
  },
};

export default nextConfig;
