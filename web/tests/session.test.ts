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
});
