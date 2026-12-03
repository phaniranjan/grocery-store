import { describe, expect, it, vi } from "vitest";
import { validateSameOriginRequest } from "@/lib/auth/csrf";
import {
  MAX_SESSION_COOKIE_BYTES,
  buildSessionCookieOptions,
  getSessionCookieName,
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

  it("rejects tampered tokens and enforces server-side expiry", () => {
    const nowSec = 1_800_000_000;
    const session: StoredSession = {
      at: "access-token",
      rt: "refresh-token",
      exp: nowSec + 60,
    };
    const keyring = { activeVersion: "v1", keys: { v1: TEST_SECRET } };
    const sealed = sealSessionCookie(session, { keyring });

    const parts = sealed.split(".");
    expect(parts).toHaveLength(4);
    const tampered = `${parts[0]}.${parts[1]}.${parts[2]}.AAAA${parts[3]?.slice(4)}`;
    expect(unsealSessionCookie(tampered, { keyring, nowSeconds: nowSec })).toBeNull();

    expect(
      unsealSessionCookie(sealed, { keyring, nowSeconds: nowSec + 60 }),
    ).toBeNull();
  });

  it("supports key rotation via versioned keyring", () => {
    const nowSec = 1_800_000_000;
    const oldSecret = "old-rotation-secret-key-at-least-32-chars!";
    const newSecret = "new-rotation-secret-key-at-least-32-chars!";
    const session: StoredSession = { at: "at-1", rt: "rt-1", exp: nowSec + 300 };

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
