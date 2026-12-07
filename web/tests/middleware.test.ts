import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { middleware } from "@/middleware";

describe("admin route middleware guard", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
  });
  it("redirects unauthenticated requests to /admin and subpaths to /admin/login", () => {
    const adminReq = new NextRequest("http://localhost:3000/admin");
    const res = middleware(adminReq);
    expect(res.status).toBe(307);
    expect(res.headers.get("location")).toBe("http://localhost:3000/admin/login");

    const subReq = new NextRequest("http://localhost:3000/admin/orders?tab=picking");
    const subRes = middleware(subReq);
    expect(subRes.status).toBe(307);
    expect(subRes.headers.get("location")).toBe(
      "http://localhost:3000/admin/login?next=%2Fadmin%2Forders%3Ftab%3Dpicking",
    );
  });

  it("allows /admin/login and requests carrying a session cookie", () => {
    const loginReq = new NextRequest("http://localhost:3000/admin/login");
    const loginRes = middleware(loginReq);
    expect(loginRes.headers.get("x-middleware-next")).toBe("1");

    const authedReq = new NextRequest("http://localhost:3000/admin", {
      headers: {
        cookie: "grocery_session=v1.sealed.cookie.payload",
      },
    });
    const authedRes = middleware(authedReq);
    expect(authedRes.headers.get("x-middleware-next")).toBe("1");
  });

  it("emits per-request nonced script-src CSP without unsafe-inline across routes", () => {
    const req1 = new NextRequest("http://localhost:3000/");
    const req2 = new NextRequest("http://localhost:3000/catalogue");

    const res1 = middleware(req1);
    const res2 = middleware(req2);

    const csp1 = res1.headers.get("Content-Security-Policy") ?? "";
    const csp2 = res2.headers.get("Content-Security-Policy") ?? "";
    expect(csp1).toContain("script-src 'self' 'nonce-");
    expect(csp1).toContain("'strict-dynamic'");
    expect(csp1).not.toContain("script-src 'self' 'unsafe-inline'");
    expect(res1.headers.get("X-Frame-Options")).toBe("DENY");
    expect(res1.headers.get("X-Content-Type-Options")).toBe("nosniff");
    expect(csp1).not.toBe(csp2);
  });

  it("reflects custom NEXT_PUBLIC_API_BASE_URL port in nonced CSP connect-src", () => {
    vi.stubEnv("NEXT_PUBLIC_API_BASE_URL", "http://localhost:8001");
    const res = middleware(new NextRequest("http://localhost:3001/"));
    const csp = res.headers.get("Content-Security-Policy") ?? "";
    expect(csp).toContain("script-src 'self' 'nonce-");
    expect(csp).toContain("connect-src 'self' http://localhost:8001 https://api.stripe.com");
  });
});
