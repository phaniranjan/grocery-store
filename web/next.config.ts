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
};

export default nextConfig;
