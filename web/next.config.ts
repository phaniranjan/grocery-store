import type { NextConfig } from "next";
import type { RemotePattern } from "next/dist/shared/lib/image-config";
import { getAllowedImageOrigins } from "./src/lib/env";

const remotePatterns: RemotePattern[] = getAllowedImageOrigins().map((origin) => {
  const parsed = new URL(origin);
  const protocol = parsed.protocol === "http:" ? "http" : "https";
  return {
    protocol,
    hostname: parsed.hostname,
    ...(parsed.port ? { port: parsed.port } : {}),
  };
});

const nextConfig: NextConfig = {
  reactStrictMode: true,
  images: {
    remotePatterns,
  },
  async headers() {
    const appEnv =
      process.env.APP_ENV?.trim() || process.env.NEXT_PUBLIC_APP_ENV?.trim() || process.env.NODE_ENV;
    const baseHeaders = [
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
