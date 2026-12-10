import { describe, expect, it, vi } from "vitest";
import { sealSessionCookie } from "@/lib/auth/session";
import { withCustomerSession } from "@/lib/customer-auth/bff-handlers";
import { createApiClient } from "@/lib/api/client";
import { handleHealthGet } from "@/lib/health";
import {
  CORRELATION_HEADER,
  REQUEST_ID_HEADER,
  logBffEvent,
  resolveCorrelationId,
  runWithCorrelationContext,
} from "@/lib/observability";

describe("Next.js BFF observability & correlation propagation", () => {
  it("accepts valid correlation/request headers and generates UUID for unsafe values", () => {
    expect(
      resolveCorrelationId(new Headers({ "X-Correlation-ID": "trace-abc_123:45" })),
    ).toBe("trace-abc_123:45");
    expect(resolveCorrelationId(new Headers({ "X-Request-ID": "req-xyz-99" }))).toBe(
      "req-xyz-99",
    );

    for (const unsafe of ["", "   ", "bad id with spaces", "<script>", "x".repeat(129)]) {
      const generated = resolveCorrelationId(new Headers({ "X-Correlation-ID": unsafe }));
      expect(generated).not.toBe(unsafe);
      expect(generated).toMatch(
        /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i,
      );
    }
  });

  it("propagates active correlation ID through createApiClient and handleHealthGet", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(JSON.stringify({ status: "ready", database: "ok" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    await runWithCorrelationContext("corr-bff-777", async () => {
      const client = createApiClient({ baseUrl: "http://127.0.0.1:8000", fetch: fetchMock });
      await client.GET("/health/live");
    });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const firstCallInit = fetchMock.mock.calls[0]?.[0] as Request;
    expect(firstCallInit.headers.get(CORRELATION_HEADER)).toBe("corr-bff-777");
    expect(firstCallInit.headers.get(REQUEST_ID_HEADER)).toBe("corr-bff-777");

    const healthFetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(JSON.stringify({ status: "ready", database: "ok" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    const healthResp = await handleHealthGet(
      new Request("http://localhost:3000/api/health?deep=true", {
        headers: { "X-Correlation-ID": "corr-health-888" },
      }),
      healthFetchMock,
    );
    expect(healthResp.headers.get(CORRELATION_HEADER)).toBe("corr-health-888");
    expect(healthResp.headers.get(REQUEST_ID_HEADER)).toBe("corr-health-888");

    const nowSec = Math.floor(Date.now() / 1000);
    const cookie = sealSessionCookie(
      {
        at: "tok-at",
        rt: "tok-rt",
        exp: nowSec + 600,
        rexp: nowSec + 3600,
        role: "CUSTOMER",
      },
      { keyring: { activeVersion: "v1", keys: { v1: "test-web-session-secret-at-least-32-chars!!" } } },
    );
    const sessionFetch = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    const bffResp = await withCustomerSession(
      cookie,
      {
        apiBaseUrl: "http://127.0.0.1:8000",
        fetch: sessionFetch,
        keyring: { activeVersion: "v1", keys: { v1: "test-web-session-secret-at-least-32-chars!!" } },
        correlationId: "corr-bff-session-555",
      },
      async ({ client, accessToken }) => {
        await client.GET("/health/live", { headers: { Authorization: `Bearer ${accessToken}` } });
        return Response.json({ ok: true }, { status: 200 });
      },
    );
    expect(bffResp.headers.get(CORRELATION_HEADER)).toBe("corr-bff-session-555");
    expect(bffResp.headers.get(REQUEST_ID_HEADER)).toBe("corr-bff-session-555");
    const forwardedReq = sessionFetch.mock.calls[0]?.[0] as Request;
    expect(forwardedReq.headers.get(CORRELATION_HEADER)).toBe("corr-bff-session-555");
  });

  it("emits redacted structured JSON BFF logs without secrets or tokens", () => {
    const errorSpy = vi.spyOn(console, "error").mockImplementation(() => undefined);
    try {
      logBffEvent("ERROR", "bff.upstream_failed", {
        correlation_id: "corr-err-1",
        operation: "GET /api/orders",
        outcome: "error",
        error_code: "UPSTREAM_503",
        error_type: "ApiClientError",
        authorization: "Bearer top-secret-token",
        cookie: "session=secret-cookie",
        message: "Failed with email=alice@example.ie and password=hunter2",
      });
      expect(errorSpy).toHaveBeenCalledTimes(1);
      const rawLine = String(errorSpy.mock.calls[0]?.[0]);
      const parsed = JSON.parse(rawLine) as Record<string, unknown>;
      expect(parsed.severity).toBe("ERROR");
      expect(parsed.service).toBe("grocery-store-web");
      expect(parsed.correlation_id).toBe("corr-err-1");
      expect(parsed.operation).toBe("GET /api/orders");
      expect(parsed.outcome).toBe("error");
      expect(parsed.error_code).toBe("UPSTREAM_503");
      expect(parsed.authorization).toBe("***");
      expect(parsed.cookie).toBe("***");
      expect(String(parsed.message)).not.toContain("hunter2");
      expect(String(parsed.message)).not.toContain("alice@example.ie");
    } finally {
      errorSpy.mockRestore();
    }
  });

  it("recursively redacts sensitive fields and tokens inside nested arrays and objects", () => {
    const errorSpy = vi.spyOn(console, "error").mockImplementation(() => undefined);
    try {
      logBffEvent("ERROR", "bff.nested_redaction", {
        correlation_id: "corr-nested-bff-1",
        operation: "POST /api/checkout",
        outcome: "error",
        attempts: [
          {
            authorization: "Bearer array-secret-token",
            cookie: "session=array-cookie",
            nested: [
              {
                password: "nested-password",
                access_token: "nested-at",
                email: "bob@example.ie",
                secret: "nested-secret",
                retries: 2,
              },
              ["Bearer deep-array-token", "Contact alice@example.ie"],
            ],
          },
        ],
      });
      expect(errorSpy).toHaveBeenCalledTimes(1);
      const rawLine = String(errorSpy.mock.calls[0]?.[0]);
      const parsed = JSON.parse(rawLine) as {
        correlation_id: string;
        operation: string;
        outcome: string;
        attempts: Array<{
          authorization: string;
          cookie: string;
          nested: [
            {
              password: string;
              access_token: string;
              email: string;
              secret: string;
              retries: number;
            },
            [string, string],
          ];
        }>;
      };
      expect(parsed.correlation_id).toBe("corr-nested-bff-1");
      expect(parsed.operation).toBe("POST /api/checkout");
      expect(parsed.outcome).toBe("error");
      expect(parsed.attempts[0]?.authorization).toBe("***");
      expect(parsed.attempts[0]?.cookie).toBe("***");
      expect(parsed.attempts[0]?.nested[0]).toEqual({
        password: "***",
        access_token: "***",
        email: "***",
        secret: "***",
        retries: 2,
      });
      expect(parsed.attempts[0]?.nested[1][0]).not.toContain("deep-array-token");
      expect(parsed.attempts[0]?.nested[1][1]).not.toContain("alice@example.ie");
    } finally {
      errorSpy.mockRestore();
    }
  });
});
