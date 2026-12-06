import { afterEach, describe, expect, it, vi } from "vitest";
import { handleHealthGet } from "@/lib/health";

describe("GET /api/health handler", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it("returns 200 ok for shallow frontend liveness checks without calling backend", async () => {
    const fetchMock = vi.fn<typeof fetch>();
    const response = await handleHealthGet(
      new Request("http://localhost:3000/api/health"),
      fetchMock,
    );

    expect(response.status).toBe(200);
    expect(response.headers.get("Cache-Control")).toBe("no-store");
    await expect(response.json()).resolves.toEqual({
      status: "ok",
      service: "grocery-store-web",
    });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("returns 200 ok with backend readiness payload when ?deep=true and backend is ready", async () => {
    vi.stubEnv("API_BASE_URL", "http://127.0.0.1:8000");
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(JSON.stringify({ status: "ready", database: "ok" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    const response = await handleHealthGet(
      new Request("http://localhost:3000/api/health?deep=true"),
      fetchMock,
    );

    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/health/ready",
      expect.objectContaining({ method: "GET", cache: "no-store" }),
    );
    expect(response.status).toBe(200);
    await expect(response.json()).resolves.toEqual({
      status: "ok",
      service: "grocery-store-web",
      backend: { status: "ready", database: "ok" },
    });
  });

  it("returns 503 degraded when ?deep=true and backend returns 503 or is unreachable", async () => {
    vi.stubEnv("API_BASE_URL", "http://127.0.0.1:8000");
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ status: "unready", database: "unavailable" }), {
          status: 503,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockRejectedValueOnce(new Error("connect ECONNREFUSED 127.0.0.1:8000"));

    const unreadyResp = await handleHealthGet(
      new Request("http://localhost:3000/api/health?deep=true"),
      fetchMock,
    );
    expect(unreadyResp.status).toBe(503);
    await expect(unreadyResp.json()).resolves.toEqual({
      status: "degraded",
      service: "grocery-store-web",
      backend: { status: "unready", database: "unavailable" },
    });

    const unreachableResp = await handleHealthGet(
      new Request("http://localhost:3000/api/health?deep=1"),
      fetchMock,
    );
    expect(unreachableResp.status).toBe(503);
    await expect(unreachableResp.json()).resolves.toEqual({
      status: "degraded",
      service: "grocery-store-web",
      backend: {
        status: "unreachable",
        error: "connect ECONNREFUSED 127.0.0.1:8000",
      },
    });
  });

  it("redacts raw backend fetch error details in production mode", async () => {
    vi.stubEnv("NODE_ENV", "production");
    vi.stubEnv("API_BASE_URL", "http://127.0.0.1:8000");
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockRejectedValueOnce(new Error("connect ECONNREFUSED 10.0.1.42:8000"));

    const unreachableResp = await handleHealthGet(
      new Request("https://shop.example.com/api/health?deep=true"),
      fetchMock,
    );
    expect(unreachableResp.status).toBe(503);
    await expect(unreachableResp.json()).resolves.toEqual({
      status: "degraded",
      service: "grocery-store-web",
      backend: {
        status: "unreachable",
        error: "Backend readiness request failed.",
      },
    });
  });

  it("forwards ?deep=true to configured custom backend port in API_BASE_URL", async () => {
    vi.stubEnv("API_BASE_URL", "http://127.0.0.1:8001");
    vi.stubEnv("NEXT_PUBLIC_API_BASE_URL", "http://localhost:8000");
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(JSON.stringify({ status: "ready", database: "ok" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    const response = await handleHealthGet(
      new Request("http://localhost:3001/api/health?deep=true"),
      fetchMock,
    );

    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8001/health/ready",
      expect.objectContaining({ method: "GET", cache: "no-store" }),
    );
    expect(response.status).toBe(200);
  });
});
