import { describe, expect, it, vi } from "vitest";
import { validateSameOriginRequest } from "@/lib/auth/csrf";
import {
  MAX_SESSION_COOKIE_BYTES,
  buildSessionCookieOptions,
  getSessionCookieName,
  isAccessTokenExpired,
  isProductionRuntime,
  resolveSessionKeyring,
  sealSessionCookie,
  unsealSessionCookie,
  type StoredSession,
} from "@/lib/auth/session";

const TEST_SECRET = "test-web-session-secret-at-least-32-chars!!";

describe("encrypted HttpOnly session cookie", () => {
  it("seals and unseals a session payload within browser cookie size limits", () => {
    const nowSec = 1_800_000_000;
    const session: StoredSession = {
      at: "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9." + "a".repeat(160) + ".sig",
      rt: "opaque-refresh-token-" + "b".repeat(40),
      exp: nowSec + 900,
      rexp: nowSec + 2_592_000,
    };

    const sealed = sealSessionCookie(session, {
      keyring: { activeVersion: "v1", keys: { v1: TEST_SECRET } },
    });

    expect(sealed.startsWith("v1.")).toBe(true);
    expect(Buffer.byteLength(sealed, "utf8")).toBeLessThan(MAX_SESSION_COOKIE_BYTES);

    const unsealed = unsealSessionCookie(sealed, {
      keyring: { activeVersion: "v1", keys: { v1: TEST_SECRET } },
      nowSeconds: nowSec + 100,
    });
    expect(unsealed).toEqual(session);
  });

  it("rejects tampered tokens and enforces server-side refresh expiry while allowing access refresh window", () => {
    const nowSec = 1_800_000_000;
    const session: StoredSession = {
      at: "access-token",
      rt: "refresh-token",
      exp: nowSec + 60,
      rexp: nowSec + 3600,
    };
    const keyring = { activeVersion: "v1", keys: { v1: TEST_SECRET } };
    const sealed = sealSessionCookie(session, { keyring });

    const parts = sealed.split(".");
    expect(parts).toHaveLength(4);
    const tampered = `${parts[0]}.${parts[1]}.${parts[2]}.AAAA${parts[3]?.slice(4)}`;
    expect(unsealSessionCookie(tampered, { keyring, nowSeconds: nowSec })).toBeNull();

    // Access token is expired at nowSec + 60, but refresh session remains active until nowSec + 3600
    expect(isAccessTokenExpired(session, nowSec)).toBe(false);
    expect(isAccessTokenExpired(session, nowSec + 35, 30)).toBe(true);
    expect(unsealSessionCookie(sealed, { keyring, nowSeconds: nowSec + 120 })).toEqual(session);

    // Hard refresh session expiry invalidates the sealed session completely
    expect(
      unsealSessionCookie(sealed, { keyring, nowSeconds: nowSec + 3600 }),
    ).toBeNull();
  });

  it("supports key rotation via versioned keyring", () => {
    const nowSec = 1_800_000_000;
    const oldSecret = "old-rotation-secret-key-at-least-32-chars!";
    const newSecret = "new-rotation-secret-key-at-least-32-chars!";
    const session: StoredSession = {
      at: "at-1",
      rt: "rt-1",
      exp: nowSec + 300,
      rexp: nowSec + 3600,
    };

    const sealedWithV1 = sealSessionCookie(session, {
      keyring: { activeVersion: "v1", keys: { v1: oldSecret } },
    });

    const unsealedWithRotatedRing = unsealSessionCookie(sealedWithV1, {
      keyring: {
        activeVersion: "v2",
        keys: { v2: newSecret, v1: oldSecret },
      },
      nowSeconds: nowSec + 10,
    });
    expect(unsealedWithRotatedRing).toEqual(session);
  });

  it("enforces production __Host- cookie prefix, attributes, and secret validation", () => {
    expect(getSessionCookieName(true)).toBe("__Host-grocery_session");
    expect(getSessionCookieName(false)).toBe("grocery_session");

    const prodOpts = buildSessionCookieOptions({ maxAgeSeconds: 900, isProduction: true });
    expect(prodOpts.httpOnly).toBe(true);
    expect(prodOpts.secure).toBe(true);
    expect(prodOpts.sameSite).toBe("lax");
    expect(prodOpts.path).toBe("/");
    expect("domain" in prodOpts).toBe(false);

    vi.stubEnv("NODE_ENV", "production");
    const prevSecret = process.env.WEB_SESSION_SECRET;
    delete process.env.WEB_SESSION_SECRET;
    try {
      expect(() => resolveSessionKeyring()).toThrow(/WEB_SESSION_SECRET/);
    } finally {
      vi.unstubAllEnvs();
      if (prevSecret !== undefined) {
        process.env.WEB_SESSION_SECRET = prevSecret;
      }
    }
  });

  it.each([
    { nodeEnv: "production", appEnv: undefined, nextAppEnv: undefined, expected: true },
    { nodeEnv: "production", appEnv: undefined, nextAppEnv: "local", expected: true },
    { nodeEnv: "production", appEnv: "development", nextAppEnv: undefined, expected: true },
    { nodeEnv: "development", appEnv: "local", nextAppEnv: "local", expected: false },
    { nodeEnv: "development", appEnv: undefined, nextAppEnv: "production", expected: true },
  ])(
    "detects production runtime without allowing downgrade ($nodeEnv / $appEnv / $nextAppEnv -> $expected)",
    ({ nodeEnv, appEnv, nextAppEnv, expected }) => {
      const prevAppEnv = process.env.APP_ENV;
      const prevNextAppEnv = process.env.NEXT_PUBLIC_APP_ENV;
      vi.stubEnv("NODE_ENV", nodeEnv);

      if (appEnv === undefined) {
        delete process.env.APP_ENV;
      } else {
        process.env.APP_ENV = appEnv;
      }
      if (nextAppEnv === undefined) {
        delete process.env.NEXT_PUBLIC_APP_ENV;
      } else {
        process.env.NEXT_PUBLIC_APP_ENV = nextAppEnv;
      }

      try {
        expect(isProductionRuntime()).toBe(expected);
      } finally {
        vi.unstubAllEnvs();
        if (prevAppEnv === undefined) {
          delete process.env.APP_ENV;
        } else {
          process.env.APP_ENV = prevAppEnv;
        }
        if (prevNextAppEnv === undefined) {
          delete process.env.NEXT_PUBLIC_APP_ENV;
        } else {
          process.env.NEXT_PUBLIC_APP_ENV = prevNextAppEnv;
        }
      }
    },
  );
});

describe("CSRF same-origin validation", () => {
  it("accepts matching Origin and rejects missing or cross-origin requests", () => {
    const validReq = new Request("https://admin.grocerystore.ie/api/auth/login", {
      method: "POST",
      headers: {
        Origin: "https://admin.grocerystore.ie",
        Host: "admin.grocerystore.ie",
      },
    });
    expect(validateSameOriginRequest(validReq)).toBe(true);

    const missingOriginReq = new Request("https://admin.grocerystore.ie/api/auth/login", {
      method: "POST",
      headers: { Host: "admin.grocerystore.ie" },
    });
    expect(validateSameOriginRequest(missingOriginReq)).toBe(false);

    const evilOriginReq = new Request("https://admin.grocerystore.ie/api/auth/login", {
      method: "POST",
      headers: {
        Origin: "https://attacker.example",
        Host: "admin.grocerystore.ie",
      },
    });
    expect(validateSameOriginRequest(evilOriginReq)).toBe(false);
  });

  it("rejects forged forwarded headers, missing Origin, and malformed Origin values", () => {
    // Attacker tries to spoof expected origin using X-Forwarded-Host / X-Forwarded-Proto
    const forgedForwardedReq = new Request("https://shop.grocerystore.ie/api/checkout/confirm", {
      method: "POST",
      headers: {
        Origin: "https://evil.example",
        Host: "shop.grocerystore.ie",
        "X-Forwarded-Host": "evil.example",
        "X-Forwarded-Proto": "https",
      },
    });
    expect(validateSameOriginRequest(forgedForwardedReq)).toBe(false);

    // Forged forwarded proto/host cannot invalidate a legitimate request either
    const legitWithForgedForwardedReq = new Request(
      "https://shop.grocerystore.ie/api/checkout/confirm",
      {
        method: "POST",
        headers: {
          Origin: "https://shop.grocerystore.ie",
          Host: "shop.grocerystore.ie",
          "X-Forwarded-Host": "evil.example",
          "X-Forwarded-Proto": "http",
        },
      },
    );
    expect(validateSameOriginRequest(legitWithForgedForwardedReq)).toBe(true);

    // Malformed Origin headers
    for (const malformedOrigin of [
      "null",
      "not-a-url",
      "https://shop.grocerystore.ie/",
      "https://shop.grocerystore.ie/checkout",
      "https://shop.grocerystore.ie?foo=bar",
      "https://user@shop.grocerystore.ie",
      "ftp://shop.grocerystore.ie",
    ]) {
      const req = new Request("https://shop.grocerystore.ie/api/checkout/confirm", {
        method: "POST",
        headers: {
          Origin: malformedOrigin,
          Host: "shop.grocerystore.ie",
        },
      });
      expect(validateSameOriginRequest(req)).toBe(false);
    }
  });

  it("prefers canonical APP_ORIGIN and restricts proxy headers to explicitly trusted hosts", () => {
    const internalProxiedReq = new Request("http://127.0.0.1:3000/api/checkout/confirm", {
      method: "POST",
      headers: {
        Origin: "https://shop.grocerystore.ie",
        Host: "127.0.0.1:3000",
        "X-Forwarded-Host": "evil.example",
        "X-Forwarded-Proto": "http",
      },
    });

    // Canonical APP_ORIGIN takes precedence and accepts genuine storefront requests
    expect(
      validateSameOriginRequest(internalProxiedReq, {
        canonicalOrigins: "https://shop.grocerystore.ie",
      }),
    ).toBe(true);

    // Canonical APP_ORIGIN also works from env var
    vi.stubEnv("APP_ORIGIN", "https://shop.grocerystore.ie");
    try {
      expect(validateSameOriginRequest(internalProxiedReq)).toBe(true);
      expect(
        validateSameOriginRequest(
          new Request("https://shop.grocerystore.ie/api/checkout/confirm", {
            method: "POST",
            headers: {
              Origin: "http://127.0.0.1:3000",
              Host: "127.0.0.1:3000",
            },
          }),
        ),
      ).toBe(false);
    } finally {
      vi.unstubAllEnvs();
    }

    // Explicit proxy trust fails closed without trustedProxyHosts
    expect(
      validateSameOriginRequest(
        new Request("http://127.0.0.1:3000/api/checkout/confirm", {
          method: "POST",
          headers: {
            Origin: "https://shop.grocerystore.ie",
            "X-Forwarded-Host": "shop.grocerystore.ie",
            "X-Forwarded-Proto": "https",
          },
        }),
        { trustProxyHeaders: true },
      ),
    ).toBe(false);

    // Explicit proxy trust accepts allowlisted host and rejects non-allowlisted or comma-injected hosts
    expect(
      validateSameOriginRequest(
        new Request("http://127.0.0.1:3000/api/checkout/confirm", {
          method: "POST",
          headers: {
            Origin: "https://shop.grocerystore.ie",
            "X-Forwarded-Host": "shop.grocerystore.ie",
            "X-Forwarded-Proto": "https",
          },
        }),
        { trustProxyHeaders: true, trustedProxyHosts: "shop.grocerystore.ie" },
      ),
    ).toBe(true);

    expect(
      validateSameOriginRequest(
        new Request("http://127.0.0.1:3000/api/checkout/confirm", {
          method: "POST",
          headers: {
            Origin: "https://evil.example",
            "X-Forwarded-Host": "evil.example, shop.grocerystore.ie",
            "X-Forwarded-Proto": "https",
          },
        }),
        { trustProxyHeaders: true, trustedProxyHosts: "shop.grocerystore.ie" },
      ),
    ).toBe(false);
  });

  it("enforces exact port matching for APP_ORIGIN and Host across multi-instance worktrees", () => {
    vi.stubEnv("APP_ORIGIN", "http://localhost:3001");
    try {
      expect(
        validateSameOriginRequest(
          new Request("http://localhost:3001/api/cart/items", {
            method: "POST",
            headers: {
              Origin: "http://localhost:3001",
              Host: "localhost:3001",
            },
          }),
        ),
      ).toBe(true);

      expect(
        validateSameOriginRequest(
          new Request("http://localhost:3001/api/cart/items", {
            method: "POST",
            headers: {
              Origin: "http://localhost:3000",
              Host: "localhost:3001",
            },
          }),
        ),
      ).toBe(false);
    } finally {
      vi.unstubAllEnvs();
    }

    vi.stubEnv("APP_ORIGIN", "");
    try {
      expect(
        validateSameOriginRequest(
          new Request("http://localhost:3001/api/cart/items", {
            method: "POST",
            headers: {
              Origin: "http://localhost:3001",
              Host: "localhost:3001",
            },
          }),
        ),
      ).toBe(true);

      expect(
        validateSameOriginRequest(
          new Request("http://localhost:3001/api/cart/items", {
            method: "POST",
            headers: {
              Origin: "http://localhost:3000",
              Host: "localhost:3001",
            },
          }),
        ),
      ).toBe(false);
    } finally {
      vi.unstubAllEnvs();
    }
  });
});
