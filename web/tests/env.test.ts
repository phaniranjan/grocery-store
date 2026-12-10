import { describe, expect, it, vi } from "vitest";
import {
  getAllowedImageOrigins,
  getApiBaseUrl,
  getServerApiBaseUrl,
  resolveAllowedImageOrigins,
  resolveApiBaseUrl,
  resolveCanonicalAppOrigins,
} from "@/lib/env";

describe("env configuration", () => {
  it("falls back to localhost backend URL in non-production environments", () => {
    expect(resolveApiBaseUrl(undefined, "development")).toBe("http://localhost:8000");
    expect(resolveApiBaseUrl("   ", "test")).toBe("http://localhost:8000");
  });

  it("strips trailing slashes from configured backend API URLs", () => {
    expect(resolveApiBaseUrl("https://api.grocerystore.ie///", "production")).toBe(
      "https://api.grocerystore.ie",
    );
    expect(resolveApiBaseUrl("http://127.0.0.1:8000/", "development")).toBe(
      "http://127.0.0.1:8000",
    );
  });

  it("rejects missing URL in production app environment and malformed URLs", () => {
    expect(() => resolveApiBaseUrl(undefined, "production")).toThrow(
      /NEXT_PUBLIC_API_BASE_URL/,
    );
    expect(() => resolveApiBaseUrl("not-a-valid-url", "development")).toThrow(
      /Invalid NEXT_PUBLIC_API_BASE_URL/,
    );
    expect(() => resolveApiBaseUrl("ftp://api.grocerystore.ie", "development")).toThrow(
      /http or https/,
    );
  });

  it("reads NEXT_PUBLIC_API_BASE_URL via getApiBaseUrl", () => {
    const prev = process.env.NEXT_PUBLIC_API_BASE_URL;
    process.env.NEXT_PUBLIC_API_BASE_URL = "http://localhost:8010/";
    try {
      expect(getApiBaseUrl()).toBe("http://localhost:8010");
    } finally {
      if (prev === undefined) {
        delete process.env.NEXT_PUBLIC_API_BASE_URL;
      } else {
        process.env.NEXT_PUBLIC_API_BASE_URL = prev;
      }
    }
  });

  it("fails explicitly when NODE_ENV is production without NEXT_PUBLIC_APP_ENV or API URL", () => {
    const prevApiUrl = process.env.NEXT_PUBLIC_API_BASE_URL;
    const prevAppEnv = process.env.NEXT_PUBLIC_APP_ENV;
    delete process.env.NEXT_PUBLIC_API_BASE_URL;
    delete process.env.NEXT_PUBLIC_APP_ENV;
    vi.stubEnv("NODE_ENV", "production");

    try {
      expect(() => getApiBaseUrl()).toThrow(/NEXT_PUBLIC_API_BASE_URL/);
    } finally {
      vi.unstubAllEnvs();
      if (prevApiUrl === undefined) {
        delete process.env.NEXT_PUBLIC_API_BASE_URL;
      } else {
        process.env.NEXT_PUBLIC_API_BASE_URL = prevApiUrl;
      }
      if (prevAppEnv === undefined) {
        delete process.env.NEXT_PUBLIC_APP_ENV;
      } else {
        process.env.NEXT_PUBLIC_APP_ENV = prevAppEnv;
      }
    }
  });

  it("parses and validates approved external image origins", () => {
    expect(resolveAllowedImageOrigins(undefined, "production")).toEqual([]);
    expect(resolveAllowedImageOrigins(" ,  ", "development")).toEqual([]);
    expect(
      resolveAllowedImageOrigins(
        "https://cdn.grocerystore.ie/assets/, https://storage.googleapis.com, https://cdn.grocerystore.ie",
        "production",
      ),
    ).toEqual(["https://cdn.grocerystore.ie", "https://storage.googleapis.com"]);

    expect(() =>
      resolveAllowedImageOrigins("http://insecure.example.com", "production"),
    ).toThrow(/https in production/);
    expect(() =>
      resolveAllowedImageOrigins("not-a-valid-origin", "development"),
    ).toThrow(/Invalid NEXT_PUBLIC_ALLOWED_IMAGE_ORIGINS/);
    expect(() =>
      resolveAllowedImageOrigins("ftp://cdn.grocerystore.ie", "development"),
    ).toThrow(/http or https/);

    vi.stubEnv("NEXT_PUBLIC_ALLOWED_IMAGE_ORIGINS", "https://storage.googleapis.com");
    try {
      expect(getAllowedImageOrigins()).toEqual(["https://storage.googleapis.com"]);
    } finally {
      vi.unstubAllEnvs();
    }
  });

  it("resolves server BFF API base URL with API_BASE_URL precedence over NEXT_PUBLIC_API_BASE_URL", () => {
    vi.stubEnv("NEXT_PUBLIC_APP_ENV", "local");
    vi.stubEnv("API_BASE_URL", "http://127.0.0.1:8001/");
    vi.stubEnv("NEXT_PUBLIC_API_BASE_URL", "http://localhost:8000");
    try {
      expect(getServerApiBaseUrl()).toBe("http://127.0.0.1:8001");
    } finally {
      vi.unstubAllEnvs();
    }

    vi.stubEnv("NEXT_PUBLIC_APP_ENV", "local");
    vi.stubEnv("API_BASE_URL", "   ");
    vi.stubEnv("NEXT_PUBLIC_API_BASE_URL", "http://localhost:8001/");
    try {
      expect(getServerApiBaseUrl()).toBe("http://localhost:8001");
    } finally {
      vi.unstubAllEnvs();
    }

    vi.stubEnv("NEXT_PUBLIC_APP_ENV", "local");
    vi.stubEnv("API_BASE_URL", "");
    vi.stubEnv("NEXT_PUBLIC_API_BASE_URL", "");
    try {
      expect(getServerApiBaseUrl()).toBe("http://localhost:8000");
    } finally {
      vi.unstubAllEnvs();
    }
  });

  it("enforces HTTPS for public API URL and APP_ORIGIN in production while allowing internal server API_BASE_URL", () => {
    expect(() => resolveApiBaseUrl("http://api.grocerystore.ie", "production")).toThrow(
      /must use https in production/,
    );
    expect(
      resolveApiBaseUrl("http://backend:8000", "production", { allowHttpInProduction: true }),
    ).toBe("http://backend:8000");

    expect(() => resolveCanonicalAppOrigins(undefined, "production")).toThrow(
      /APP_ORIGIN must be configured/,
    );
    expect(() => resolveCanonicalAppOrigins("http://shop.grocerystore.ie", "production")).toThrow(
      /APP_ORIGIN must use https/,
    );
    expect(
      resolveCanonicalAppOrigins("https://shop.grocerystore.ie/, https://admin.grocerystore.ie", "production"),
    ).toEqual(["https://shop.grocerystore.ie", "https://admin.grocerystore.ie"]);
  });
});
