import { describe, expect, it, vi } from "vitest";
import { createApiClient, unwrapApiResult } from "@/lib/api/client";
import { ApiClientError } from "@/lib/api/errors";

describe("typed OpenAPI client foundation", () => {
  it("configures baseUrl cleanly and executes typed GET requests", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(
        JSON.stringify({
          id: "11111111-1111-1111-1111-111111111111",
          email: "manager@grocerystore.ie",
          role: "STORE_MANAGER",
          is_active: true,
          email_verified_at: null,
          created_at: "2026-12-03T10:00:00Z",
        }),
        {
          status: 200,
          headers: { "Content-Type": "application/json" },
        },
      ),
    );

    const client = createApiClient({
      baseUrl: "http://localhost:8000///",
      fetch: fetchMock,
    });

    const user = await unwrapApiResult(
      client.GET("/api/v1/auth/me", {
        headers: {
          Authorization: "Bearer test-access-token",
        },
      }),
    );

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const firstRequest = fetchMock.mock.calls[0]?.[0];
    expect(firstRequest).toBeInstanceOf(Request);
    expect((firstRequest as Request).url).toBe("http://localhost:8000/api/v1/auth/me");
    expect((firstRequest as Request).headers.get("Authorization")).toBe(
      "Bearer test-access-token",
    );
    expect(user.email).toBe("manager@grocerystore.ie");
    expect(user.role).toBe("STORE_MANAGER");
  });

  it("handles 204 No Content responses without throwing", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValue(new Response(null, { status: 204 }));

    const client = createApiClient({
      baseUrl: "http://localhost:8000",
      fetch: fetchMock,
    });

    const result = await unwrapApiResult(client.POST("/api/v1/auth/logout"));
    expect(result).toBeUndefined();
  });

  it("maps backend DomainException envelopes into ApiClientError", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(
        JSON.stringify({
          error: {
            code: "INVALID_CREDENTIALS",
            message: "Invalid email or password.",
            details: { attempt: 1 },
            request_id: "req-auth-401",
          },
        }),
        {
          status: 401,
          headers: { "Content-Type": "application/json" },
        },
      ),
    );

    const client = createApiClient({
      baseUrl: "http://localhost:8000",
      fetch: fetchMock,
    });

    let caught: unknown;
    try {
      await unwrapApiResult(
        client.POST("/api/v1/auth/login", {
          body: { email: "user@example.ie", password: "wrong" },
        }),
      );
    } catch (error) {
      caught = error;
    }

    expect(caught).toBeInstanceOf(ApiClientError);
    const apiError = caught as ApiClientError;
    expect(apiError.status).toBe(401);
    expect(apiError.code).toBe("INVALID_CREDENTIALS");
    expect(apiError.message).toBe("Invalid email or password.");
    expect(apiError.details).toEqual({ attempt: 1 });
    expect(apiError.requestId).toBe("req-auth-401");
  });

  it("maps FastAPI 422 validation errors and falls back to X-Request-ID header", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(
        JSON.stringify({
          detail: [
            {
              loc: ["body", "email"],
              msg: "value is not a valid email address",
              type: "value_error",
            },
          ],
        }),
        {
          status: 422,
          headers: {
            "Content-Type": "application/json",
            "X-Request-ID": "req-val-422",
          },
        },
      ),
    );

    const client = createApiClient({
      baseUrl: "http://localhost:8000",
      fetch: fetchMock,
    });

    await expect(
      unwrapApiResult(
        client.POST("/api/v1/auth/login", {
          body: { email: "bad", password: "secret" },
        }),
      ),
    ).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
      requestId: "req-val-422",
      message: expect.stringContaining("value is not a valid email address"),
    });
  });

  it("maps unexpected HTTP failures and network errors cleanly", async () => {
    const networkFetch = vi
      .fn<typeof fetch>()
      .mockRejectedValue(new TypeError("Failed to fetch"));

    const client = createApiClient({
      baseUrl: "http://localhost:8000",
      fetch: networkFetch,
    });

    await expect(unwrapApiResult(client.GET("/api/v1/auth/me"))).rejects.toMatchObject({
      status: 0,
      code: "NETWORK_ERROR",
    });

    const serverErrorFetch = vi.fn<typeof fetch>().mockResolvedValue(
      new Response("Bad Gateway", {
        status: 502,
        headers: { "X-Request-ID": "req-gw-502" },
      }),
    );
    const gwClient = createApiClient({
      baseUrl: "http://localhost:8000",
      fetch: serverErrorFetch,
    });

    await expect(unwrapApiResult(gwClient.GET("/api/v1/auth/me"))).rejects.toMatchObject({
      status: 502,
      code: "HTTP_ERROR",
      requestId: "req-gw-502",
    });
  });
});
