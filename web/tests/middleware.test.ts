import { NextRequest } from "next/server";
import { describe, expect, it } from "vitest";
import { middleware } from "@/middleware";

describe("admin route middleware guard", () => {
  it("redirects unauthenticated requests to /admin and subpaths to /admin/login", () => {
    const adminReq = new NextRequest("http://localhost:3000/admin");
    const res = middleware(adminReq);
    expect(res.status).toBe(307);
    expect(res.headers.get("location")).toBe("http://localhost:3000/admin/login");

    const subReq = new NextRequest("http://localhost:3000/admin/orders");
    const subRes = middleware(subReq);
    expect(subRes.status).toBe(307);
    expect(subRes.headers.get("location")).toBe("http://localhost:3000/admin/login");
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
});
