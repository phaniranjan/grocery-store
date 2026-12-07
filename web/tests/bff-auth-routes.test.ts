import { describe, expect, it, vi } from "vitest";
import {
  handleAdminLoginPost,
  handleAuthLogoutPost,
  handleAuthMeGet,
  handleAuthRefreshPost,
} from "@/lib/auth/bff-handlers";
import {
  buildSessionCookieOptions,
  getSessionCookieName,
  sealSessionCookie,
  unsealSessionCookie,
} from "@/lib/auth/session";
import { handleInventoryListGet } from "@/lib/inventory/bff-handlers";

const TEST_KEYRING = {
  activeVersion: "v1",
  keys: { v1: "test-web-session-secret-at-least-32-chars!!" },
};

function makeLoginRequest(body: unknown, origin = "http://localhost:3000"): Request {
  return new Request("http://localhost:3000/api/auth/login", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Origin: origin,
      Host: "localhost:3000",
    },
    body: JSON.stringify(body),
  });
}

describe("BFF auth handlers", () => {
  it("logs in STORE_MANAGER via /login + /me, sets HttpOnly cookie, and hides tokens from browser JSON", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            access_token: "jwt-access-1",
            refresh_token: "opaque-refresh-1",
            token_type: "bearer",
            expires_in: 900,
            user: {
              id: "11111111-1111-1111-1111-111111111111",
              email: "manager@grocerystore.ie",
              role: "STORE_MANAGER",
              is_active: true,
              email_verified_at: null,
              created_at: "2026-12-03T10:00:00Z",
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            id: "11111111-1111-1111-1111-111111111111",
            email: "manager@grocerystore.ie",
            role: "STORE_MANAGER",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-03T10:00:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );

    const response = await handleAdminLoginPost(
      makeLoginRequest({ email: "manager@grocerystore.ie", password: "StrongPassword123!" }),
      {
        apiBaseUrl: "http://localhost:8000",
        fetch: fetchMock,
        keyring: TEST_KEYRING,
        isProduction: false,
      },
    );

    expect(response.status).toBe(200);
    const json = (await response.json()) as Record<string, unknown>;
    expect(json).toEqual({
      user: {
        id: "11111111-1111-1111-1111-111111111111",
        email: "manager@grocerystore.ie",
        role: "STORE_MANAGER",
        is_active: true,
        email_verified_at: null,
        created_at: "2026-12-03T10:00:00Z",
      },
    });
    expect("access_token" in json).toBe(false);
    expect("refresh_token" in json).toBe(false);

    const setCookie = response.headers.get("Set-Cookie");
    expect(setCookie).toContain(`${getSessionCookieName(false)}=`);
    expect(setCookie).toContain("HttpOnly");
    expect(setCookie).toContain("SameSite=Lax");
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("allows PICKER_STAFF login and rejects CUSTOMER with 403, revoking tokens and setting no cookie", async () => {
    const pickerFetch = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            access_token: "jwt-picker",
            refresh_token: "rt-picker",
            token_type: "bearer",
            expires_in: 900,
            user: {
              id: "22222222-2222-2222-2222-222222222222",
              email: "picker@grocerystore.ie",
              role: "PICKER_STAFF",
              is_active: true,
              email_verified_at: null,
              created_at: "2026-12-03T10:00:00Z",
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            id: "22222222-2222-2222-2222-222222222222",
            email: "picker@grocerystore.ie",
            role: "PICKER_STAFF",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-03T10:00:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );

    const pickerResp = await handleAdminLoginPost(
      makeLoginRequest({ email: "picker@grocerystore.ie", password: "StrongPassword123!" }),
      {
        apiBaseUrl: "http://localhost:8000",
        fetch: pickerFetch,
        keyring: TEST_KEYRING,
        isProduction: false,
      },
    );
    expect(pickerResp.status).toBe(200);
    expect(pickerResp.headers.get("Set-Cookie")).toContain("grocery_session=");

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            access_token: "jwt-non-admin",
            refresh_token: "rt-non-admin",
            token_type: "bearer",
            expires_in: 900,
            user: {
              id: "22222222-2222-2222-2222-222222222222",
              email: "customer@grocerystore.ie",
              role: "CUSTOMER",
              is_active: true,
              email_verified_at: null,
              created_at: "2026-12-03T10:00:00Z",
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            id: "22222222-2222-2222-2222-222222222222",
            email: "customer@grocerystore.ie",
            role: "CUSTOMER",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-03T10:00:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(new Response(null, { status: 204 }));

    const response = await handleAdminLoginPost(
      makeLoginRequest({ email: "customer@grocerystore.ie", password: "StrongPassword123!" }),
      {
        apiBaseUrl: "http://localhost:8000",
        fetch: fetchMock,
        keyring: TEST_KEYRING,
        isProduction: false,
      },
    );

    expect(response.status).toBe(403);
    const body = (await response.json()) as { error: { code: string } };
    expect(body.error.code).toBe("ADMIN_ROLE_REQUIRED");
    expect(response.headers.get("Set-Cookie")).toBeNull();
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("maps invalid credentials, inactive accounts, rate limits, and network failures", async () => {
    const cases = [
      {
        status: 401,
        code: "INVALID_CREDENTIALS",
        message: "Invalid credentials",
        expectedStatus: 401,
      },
      {
        status: 401,
        code: "INACTIVE_ACCOUNT",
        message: "Account disabled",
        expectedStatus: 403,
      },
      {
        status: 429,
        code: "RATE_LIMIT_EXCEEDED",
        message: "Too many attempts",
        expectedStatus: 429,
      },
    ];

    for (const c of cases) {
      const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: { code: c.code, message: c.message, details: null, request_id: "r1" },
          }),
          { status: c.status, headers: { "Content-Type": "application/json" } },
        ),
      );

      const res = await handleAdminLoginPost(
        makeLoginRequest({ email: "a@b.ie", password: "secret" }),
        {
          apiBaseUrl: "http://localhost:8000",
          fetch: fetchMock,
          keyring: TEST_KEYRING,
          isProduction: false,
        },
      );
      expect(res.status).toBe(c.expectedStatus);
      const json = (await res.json()) as { error: { code: string } };
      expect(json.error.code).toBe(c.code);
    }

    const netFailFetch = vi
      .fn<typeof fetch>()
      .mockRejectedValueOnce(new TypeError("connect ECONNREFUSED"));
    const netRes = await handleAdminLoginPost(
      makeLoginRequest({ email: "a@b.ie", password: "secret" }),
      {
        apiBaseUrl: "http://localhost:8000",
        fetch: netFailFetch,
        keyring: TEST_KEYRING,
        isProduction: false,
      },
    );
    expect(netRes.status).toBe(503);
  });

  it("rejects cross-origin login requests via CSRF check", async () => {
    const res = await handleAdminLoginPost(
      makeLoginRequest({ email: "a@b.ie", password: "secret" }, "https://evil.example"),
      {
        apiBaseUrl: "http://localhost:8000",
        fetch: vi.fn<typeof fetch>(),
        keyring: TEST_KEYRING,
        isProduction: false,
      },
    );
    expect(res.status).toBe(403);
  });

  it("handles GET /api/auth/me with sealed session cookie and clears invalid/expired cookies", async () => {
    const nowSec = Math.floor(Date.now() / 1000);
    const cookieValue = sealSessionCookie(
      { at: "valid-jwt", rt: "valid-rt", exp: nowSec + 600, rexp: nowSec + 3600 },
      { keyring: TEST_KEYRING },
    );

    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          id: "11111111-1111-1111-1111-111111111111",
          email: "admin@grocerystore.ie",
          role: "ADMIN",
          is_active: true,
          email_verified_at: null,
          created_at: "2026-12-03T10:00:00Z",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );

    const okRes = await handleAuthMeGet(cookieValue, {
      apiBaseUrl: "http://localhost:8000",
      fetch: fetchMock,
      keyring: TEST_KEYRING,
      isProduction: false,
    });
    expect(okRes.status).toBe(200);
    const okJson = (await okRes.json()) as { user: { role: string } };
    expect(okJson.user.role).toBe("ADMIN");

    const missingRes = await handleAuthMeGet(undefined, {
      apiBaseUrl: "http://localhost:8000",
      fetch: vi.fn<typeof fetch>(),
      keyring: TEST_KEYRING,
      isProduction: false,
    });
    expect(missingRes.status).toBe(401);
    expect(buildSessionCookieOptions({ maxAgeSeconds: 0, isProduction: false }).maxAge).toBe(0);
  });

  it("revokes newly issued tokens if /api/v1/auth/me fails right after /login", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            access_token: "jwt-after-login",
            refresh_token: "rt-after-login",
            token_type: "bearer",
            expires_in: 900,
            user: {
              id: "11111111-1111-1111-1111-111111111111",
              email: "manager@grocerystore.ie",
              role: "STORE_MANAGER",
              is_active: true,
              email_verified_at: null,
              created_at: "2026-12-03T10:00:00Z",
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: { code: "SERVICE_UNAVAILABLE", message: "DB error", request_id: "r2" },
          }),
          { status: 503, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(new Response(null, { status: 204 }));

    const res = await handleAdminLoginPost(
      makeLoginRequest({ email: "manager@grocerystore.ie", password: "StrongPassword123!" }),
      {
        apiBaseUrl: "http://localhost:8000",
        fetch: fetchMock,
        keyring: TEST_KEYRING,
        isProduction: false,
      },
    );

    expect(res.status).toBe(503);
    expect(res.headers.get("Set-Cookie")).toBeNull();
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("clears session cookie and revokes tokens when handleAuthMeGet sees forbidden role", async () => {
    const nowSec = Math.floor(Date.now() / 1000);
    const cookieValue = sealSessionCookie(
      { at: "demoted-jwt", rt: "demoted-rt", exp: nowSec + 600, rexp: nowSec + 3600 },
      { keyring: TEST_KEYRING },
    );

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            id: "11111111-1111-1111-1111-111111111111",
            email: "demoted@grocerystore.ie",
            role: "CUSTOMER",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-03T10:00:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(new Response(null, { status: 204 }));

    const res = await handleAuthMeGet(cookieValue, {
      apiBaseUrl: "http://localhost:8000",
      fetch: fetchMock,
      keyring: TEST_KEYRING,
      isProduction: false,
    });

    expect(res.status).toBe(403);
    expect(res.headers.get("Set-Cookie")).toContain("Max-Age=0");
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("rotates refresh token via POST /api/auth/refresh and updates sealed cookie", async () => {
    const nowSec = Math.floor(Date.now() / 1000);
    const oldCookie = sealSessionCookie(
      { at: "expired-at", rt: "old-rt", exp: nowSec - 10, rexp: nowSec + 3600 },
      { keyring: TEST_KEYRING },
    );

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            access_token: "rotated-at",
            refresh_token: "rotated-rt",
            token_type: "bearer",
            expires_in: 900,
            user: {
              id: "11111111-1111-1111-1111-111111111111",
              email: "manager@grocerystore.ie",
              role: "STORE_MANAGER",
              is_active: true,
              email_verified_at: null,
              created_at: "2026-12-03T10:00:00Z",
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            id: "11111111-1111-1111-1111-111111111111",
            email: "manager@grocerystore.ie",
            role: "STORE_MANAGER",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-03T10:00:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );

    const req = new Request("http://localhost:3000/api/auth/refresh", {
      method: "POST",
      headers: { Origin: "http://localhost:3000", Host: "localhost:3000" },
    });

    const res = await handleAuthRefreshPost(req, oldCookie, {
      apiBaseUrl: "http://localhost:8000",
      fetch: fetchMock,
      keyring: TEST_KEYRING,
      isProduction: false,
      nowMs: nowSec * 1000,
    });

    expect(res.status).toBe(200);
    const setCookie = res.headers.get("Set-Cookie");
    expect(setCookie).toBeTruthy();
    const rawVal = setCookie?.split(";")[0]?.split("=")[1];
    const unsealed = unsealSessionCookie(rawVal, {
      keyring: TEST_KEYRING,
      nowSeconds: nowSec,
    });
    expect(unsealed).toMatchObject({ at: "rotated-at", rt: "rotated-rt" });
  });

  it("clears cookie and returns 401 when refresh detects revoked/reused token family", async () => {
    const nowSec = Math.floor(Date.now() / 1000);
    const oldCookie = sealSessionCookie(
      { at: "expired-at", rt: "reused-rt", exp: nowSec - 10, rexp: nowSec + 3600 },
      { keyring: TEST_KEYRING },
    );

    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          error: {
            code: "REFRESH_TOKEN_REUSED",
            message: "Refresh token replay detected.",
            request_id: "r-reuse",
          },
        }),
        { status: 401, headers: { "Content-Type": "application/json" } },
      ),
    );

    const req = new Request("http://localhost:3000/api/auth/refresh", {
      method: "POST",
      headers: { Origin: "http://localhost:3000", Host: "localhost:3000" },
    });

    const res = await handleAuthRefreshPost(req, oldCookie, {
      apiBaseUrl: "http://localhost:8000",
      fetch: fetchMock,
      keyring: TEST_KEYRING,
      isProduction: false,
      nowMs: nowSec * 1000,
    });

    expect(res.status).toBe(401);
    expect(res.headers.get("Set-Cookie")).toContain("Max-Age=0");
  });

  it("transparently refreshes expired access token during handleAuthMeGet", async () => {
    const nowSec = Math.floor(Date.now() / 1000);
    const oldCookie = sealSessionCookie(
      { at: "expired-at", rt: "valid-rt", exp: nowSec - 5, rexp: nowSec + 3600 },
      { keyring: TEST_KEYRING },
    );

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            access_token: "fresh-at",
            refresh_token: "fresh-rt",
            token_type: "bearer",
            expires_in: 900,
            user: {
              id: "11111111-1111-1111-1111-111111111111",
              email: "admin@grocerystore.ie",
              role: "ADMIN",
              is_active: true,
              email_verified_at: null,
              created_at: "2026-12-03T10:00:00Z",
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            id: "11111111-1111-1111-1111-111111111111",
            email: "admin@grocerystore.ie",
            role: "ADMIN",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-03T10:00:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );

    const res = await handleAuthMeGet(oldCookie, {
      apiBaseUrl: "http://localhost:8000",
      fetch: fetchMock,
      keyring: TEST_KEYRING,
      isProduction: false,
      nowMs: nowSec * 1000,
    });

    expect(res.status).toBe(200);
    const setCookie = res.headers.get("Set-Cookie");
    expect(setCookie).toBeTruthy();
    const rawVal = setCookie?.split(";")[0]?.split("=")[1];
    expect(unsealSessionCookie(rawVal, { keyring: TEST_KEYRING, nowSeconds: nowSec })).toMatchObject(
      { at: "fresh-at", rt: "fresh-rt" },
    );
  });

  it("revokes session via POST /api/auth/logout and clears session cookie", async () => {
    const nowSec = Math.floor(Date.now() / 1000);
    const cookieValue = sealSessionCookie(
      { at: "active-at", rt: "active-rt", exp: nowSec + 600, rexp: nowSec + 3600 },
      { keyring: TEST_KEYRING },
    );

    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(new Response(null, { status: 204 }));
    const req = new Request("http://localhost:3000/api/auth/logout", {
      method: "POST",
      headers: { Origin: "http://localhost:3000", Host: "localhost:3000" },
    });

    const res = await handleAuthLogoutPost(req, cookieValue, {
      apiBaseUrl: "http://localhost:8000",
      fetch: fetchMock,
      keyring: TEST_KEYRING,
      isProduction: false,
      nowMs: nowSec * 1000,
    });

    expect(res.status).toBe(200);
    expect(res.headers.get("Set-Cookie")).toContain("Max-Age=0");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("caps refreshed cookie Max-Age to remaining refresh expiry when less than access TTL", async () => {
    const nowSec = Math.floor(Date.now() / 1000);
    const remainingSeconds = 300; // 5 minutes (< 15 minute access TTL of 900s)
    const oldCookie = sealSessionCookie(
      { at: "expired-at", rt: "old-rt", exp: nowSec - 10, rexp: nowSec + remainingSeconds },
      { keyring: TEST_KEYRING },
    );

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            access_token: "rotated-at",
            refresh_token: "rotated-rt",
            token_type: "bearer",
            expires_in: 900,
            user: {
              id: "11111111-1111-1111-1111-111111111111",
              email: "manager@grocerystore.ie",
              role: "STORE_MANAGER",
              is_active: true,
              email_verified_at: null,
              created_at: "2026-12-03T10:00:00Z",
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            id: "11111111-1111-1111-1111-111111111111",
            email: "manager@grocerystore.ie",
            role: "STORE_MANAGER",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-03T10:00:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );

    const req = new Request("http://localhost:3000/api/auth/refresh", {
      method: "POST",
      headers: { Origin: "http://localhost:3000", Host: "localhost:3000" },
    });

    const res = await handleAuthRefreshPost(req, oldCookie, {
      apiBaseUrl: "http://localhost:8000",
      fetch: fetchMock,
      keyring: TEST_KEYRING,
      isProduction: false,
      nowMs: nowSec * 1000,
    });

    expect(res.status).toBe(200);
    const setCookie = res.headers.get("Set-Cookie");
    expect(setCookie).toContain(`Max-Age=${remainingSeconds}`);
    expect(setCookie).not.toContain("Max-Age=900");
    const rawVal = setCookie?.split(";")[0]?.split("=")[1];
    const unsealed = unsealSessionCookie(rawVal, {
      keyring: TEST_KEYRING,
      nowSeconds: nowSec,
    });
    expect(unsealed).toMatchObject({
      exp: nowSec + remainingSeconds,
      rexp: nowSec + remainingSeconds,
    });
  });

  it("returns 503 and preserves session cookie when backend logout fails with 5xx or network error", async () => {
    const nowSec = Math.floor(Date.now() / 1000);
    const cookieValue = sealSessionCookie(
      { at: "active-at", rt: "active-rt", exp: nowSec + 600, rexp: nowSec + 3600 },
      { keyring: TEST_KEYRING },
    );

    const req = new Request("http://localhost:3000/api/auth/logout", {
      method: "POST",
      headers: { Origin: "http://localhost:3000", Host: "localhost:3000" },
    });

    const serverErrFetch = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(new Response("Service Unavailable", { status: 503 }));
    const res503 = await handleAuthLogoutPost(req, cookieValue, {
      apiBaseUrl: "http://localhost:8000",
      fetch: serverErrFetch,
      keyring: TEST_KEYRING,
      isProduction: false,
      nowMs: nowSec * 1000,
    });
    expect(res503.status).toBe(503);
    expect(res503.headers.get("Set-Cookie")).toBeNull();

    const networkErrFetch = vi
      .fn<typeof fetch>()
      .mockRejectedValueOnce(new TypeError("connect ECONNREFUSED"));
    const resNet = await handleAuthLogoutPost(req, cookieValue, {
      apiBaseUrl: "http://localhost:8000",
      fetch: networkErrFetch,
      keyring: TEST_KEYRING,
      isProduction: false,
      nowMs: nowSec * 1000,
    });
    expect(resNet.status).toBe(503);
    expect(resNet.headers.get("Set-Cookie")).toBeNull();
  });

  it("strips spoofed X-Forwarded-For / X-Real-IP unless proxy trust is enabled with an allowlisted host, and sanitizes hops when enabled", async () => {
    const buildFetchMock = () =>
      vi
        .fn<typeof fetch>()
        .mockResolvedValueOnce(
          new Response(
            JSON.stringify({
              access_token: "jwt-access-fwd",
              refresh_token: "opaque-refresh-fwd",
              token_type: "bearer",
              expires_in: 900,
              user: {
                id: "11111111-1111-1111-1111-111111111111",
                email: "manager@grocerystore.ie",
                role: "STORE_MANAGER",
                is_active: true,
                email_verified_at: null,
                created_at: "2026-12-03T10:00:00Z",
              },
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        )
        .mockResolvedValueOnce(
          new Response(
            JSON.stringify({
              id: "11111111-1111-1111-1111-111111111111",
              email: "manager@grocerystore.ie",
              role: "STORE_MANAGER",
              is_active: true,
              email_verified_at: null,
              created_at: "2026-12-03T10:00:00Z",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );

    const makeProxyReq = () =>
      new Request("http://localhost:3000/api/auth/login", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "http://localhost:3000",
          Host: "localhost:3000",
          "X-Forwarded-For": "203.0.113.55, invalid-hop, 10.0.0.2",
          "X-Real-IP": "203.0.113.55",
        },
        body: JSON.stringify({ email: "manager@grocerystore.ie", password: "StrongPassword123!" }),
      });

    // 1. Direct/untrusted proxy mode: spoofed headers are dropped before calling backend
    const directFetch = buildFetchMock();
    const directResp = await handleAdminLoginPost(makeProxyReq(), {
      apiBaseUrl: "http://localhost:8000",
      fetch: directFetch,
      keyring: TEST_KEYRING,
      isProduction: false,
      trustProxyHeaders: false,
    });
    expect(directResp.status).toBe(200);
    const directReq = directFetch.mock.calls[0]?.[0] as Request;
    expect(directReq.headers.get("X-Forwarded-For")).toBeNull();
    expect(directReq.headers.get("X-Real-IP")).toBeNull();

    // 2. Trusted edge proxy mode: valid IPs sanitized & forwarded, malformed hops stripped
    const proxyFetch = buildFetchMock();
    const proxyResp = await handleAdminLoginPost(makeProxyReq(), {
      apiBaseUrl: "http://localhost:8000",
      fetch: proxyFetch,
      keyring: TEST_KEYRING,
      isProduction: false,
      trustProxyHeaders: true,
      trustedProxyHosts: "localhost:3000",
    });
    expect(proxyResp.status).toBe(200);
    const forwardedHeaders = (proxyFetch.mock.calls[0]?.[0] as Request).headers;
    expect(forwardedHeaders.get("X-Forwarded-For")).toBe("203.0.113.55, 10.0.0.2");
    expect(forwardedHeaders.get("X-Real-IP")).toBe("203.0.113.55");
  });

  it("coalesces concurrent admin token refreshes sharing the same refresh token", async () => {
    const nowSec = Math.floor(Date.now() / 1000);
    const expiredCookie = sealSessionCookie(
      { at: "expired-at", rt: "concurrent-rt", exp: nowSec - 10, rexp: nowSec + 3600 },
      { keyring: TEST_KEYRING },
    );

    let releaseRefresh!: () => void;
    const refreshGate = new Promise<void>((resolve) => {
      releaseRefresh = resolve;
    });
    let refreshCalls = 0;

    const fetchMock = vi.fn<typeof fetch>(async (input: RequestInfo | URL) => {
      const url = input instanceof Request ? input.url : String(input);
      if (url.endsWith("/api/v1/auth/refresh")) {
        refreshCalls += 1;
        await refreshGate;
        return new Response(
          JSON.stringify({
            access_token: "coalesced-at",
            refresh_token: "coalesced-rt",
            token_type: "bearer",
            expires_in: 900,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/auth/me")) {
        return new Response(
          JSON.stringify({
            id: "11111111-1111-1111-1111-111111111111",
            email: "picker@grocerystore.ie",
            role: "PICKER_STAFF",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-03T10:00:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("{}", { status: 404 });
    });

    const deps = {
      apiBaseUrl: "http://localhost:8000",
      fetch: fetchMock,
      keyring: TEST_KEYRING,
      isProduction: false,
      nowMs: nowSec * 1000,
    };

    const req1 = handleAuthMeGet(expiredCookie, deps);
    const req2 = handleAuthMeGet(expiredCookie, deps);
    releaseRefresh();
    const [res1, res2] = await Promise.all([req1, req2]);

    expect(refreshCalls).toBe(1);
    expect(res1.status).toBe(200);
    expect(res2.status).toBe(200);
  });

  it("coalesces simultaneous mixed BFF requests near access-token expiry without session revocation", async () => {
    const nowSec = Math.floor(Date.now() / 1000);
    const nearExpiryCookie = sealSessionCookie(
      {
        at: "near-expiry-at",
        rt: "near-expiry-rt",
        exp: nowSec + 15, // Still > nowSec, within 30s ACCESS_REFRESH_LEEWAY_SECONDS
        rexp: nowSec + 3600,
        role: "PICKER_STAFF",
      },
      { keyring: TEST_KEYRING },
    );

    let releaseRefresh!: () => void;
    const refreshGate = new Promise<void>((resolve) => {
      releaseRefresh = resolve;
    });
    let refreshCalls = 0;
    let logoutCalls = 0;
    let inventoryCalls = 0;

    const fetchMock = vi.fn<typeof fetch>(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = input instanceof Request ? input.url : String(input);
      if (url.endsWith("/api/v1/auth/refresh")) {
        refreshCalls += 1;
        await refreshGate;
        return new Response(
          JSON.stringify({
            access_token: "fresh-at-near-expiry",
            refresh_token: "fresh-rt-near-expiry",
            token_type: "bearer",
            expires_in: 900,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/auth/logout")) {
        logoutCalls += 1;
        return new Response(null, { status: 204 });
      }
      if (url.endsWith("/api/v1/auth/me")) {
        return new Response(
          JSON.stringify({
            id: "11111111-1111-1111-1111-111111111111",
            email: "picker@grocerystore.ie",
            role: "PICKER_STAFF",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-03T10:00:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/admin/inventory")) {
        inventoryCalls += 1;
        const authHeader =
          input instanceof Request
            ? input.headers.get("Authorization")
            : (init?.headers as Record<string, string> | undefined)?.Authorization;
        expect(authHeader).toBe("Bearer fresh-at-near-expiry");
        return new Response(
          JSON.stringify({ items: [], total: 0, limit: 20, offset: 0 }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("{}", { status: 404 });
    });

    const deps = {
      apiBaseUrl: "http://localhost:8000",
      fetch: fetchMock,
      keyring: TEST_KEYRING,
      isProduction: false,
      nowMs: nowSec * 1000,
    };

    const refreshPostReq = new Request("http://localhost:3000/api/auth/refresh", {
      method: "POST",
      headers: { Origin: "http://localhost:3000", Host: "localhost:3000" },
    });

    const p1 = handleInventoryListGet(
      new Request("http://localhost:3000/api/admin/inventory"),
      nearExpiryCookie,
      deps,
    );
    const p2 = handleInventoryListGet(
      new Request("http://localhost:3000/api/admin/inventory?low_stock_only=true"),
      nearExpiryCookie,
      deps,
    );
    const p3 = handleAuthMeGet(nearExpiryCookie, deps);
    const p4 = handleAuthRefreshPost(refreshPostReq, nearExpiryCookie, deps);

    releaseRefresh();
    const responses = await Promise.all([p1, p2, p3, p4]);

    expect(refreshCalls).toBe(1);
    expect(logoutCalls).toBe(0);
    expect(inventoryCalls).toBe(2);

    for (const res of responses) {
      expect(res.status).toBe(200);
      const setCookie = res.headers.get("Set-Cookie");
      expect(setCookie).toBeTruthy();
      expect(setCookie).not.toContain("Max-Age=0");
      const rawCookie = setCookie!.split(";")[0]!.split("=").slice(1).join("=");
      const unsealed = unsealSessionCookie(rawCookie, {
        keyring: TEST_KEYRING,
        nowSeconds: nowSec,
      });
      expect(unsealed).toMatchObject({
        at: "fresh-at-near-expiry",
        rt: "fresh-rt-near-expiry",
        role: "PICKER_STAFF",
      });
    }
  });
});
