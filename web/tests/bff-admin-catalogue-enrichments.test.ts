import { describe, expect, it, vi } from "vitest";
import {
  handleAdminEnrichmentDetailGet,
  handleAdminEnrichmentRejectPost,
  handleAdminEnrichmentReviewPost,
  handleAdminEnrichmentRetryPost,
  handleAdminEnrichmentsGet,
  handleAdminEnrichmentsPost,
} from "@/lib/admin-catalogue/bff-handlers";
import type { UserRole } from "@/lib/auth/roles";
import { sealSessionCookie } from "@/lib/auth/session";

const TEST_KEYRING = {
  activeVersion: "v1",
  keys: { v1: "test-web-session-secret-at-least-32-chars!!" },
};
const NOW_MS = 1_800_000_000_000;
const ENRICHMENT_ID = "11111111-1111-1111-1111-111111111111";

function makeCookie(role: UserRole = "STORE_MANAGER"): string {
  const nowSec = Math.floor(NOW_MS / 1000);
  return sealSessionCookie(
    {
      at: "valid-token",
      rt: "valid-refresh",
      exp: nowSec + 600,
      rexp: nowSec + 3600,
      role,
    },
    { keyring: TEST_KEYRING },
  );
}

function sameOriginHeaders(): Record<string, string> {
  return {
    "Content-Type": "application/json",
    Origin: "http://localhost:3000",
    Host: "localhost:3000",
  };
}

describe("Admin catalogue enrichment BFF handlers", () => {
  it("enforces manager RBAC, CSRF origin, and UUID validation", async () => {
    const pickerCookie = makeCookie("PICKER_STAFF");
    const managerCookie = makeCookie("STORE_MANAGER");
    const fetchMock = vi.fn<typeof fetch>();
    const deps = {
      apiBaseUrl: "http://localhost:8000",
      fetch: fetchMock,
      keyring: TEST_KEYRING,
      isProduction: false,
      nowMs: NOW_MS,
    };

    const pickerList = await handleAdminEnrichmentsGet(
      new Request("http://localhost:3000/api/admin/catalogue/enrichments"),
      pickerCookie,
      deps,
    );
    expect(pickerList.status).toBe(403);

    const badCsrf = await handleAdminEnrichmentsPost(
      new Request("http://localhost:3000/api/admin/catalogue/enrichments", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "https://evil.example.com",
          Host: "localhost:3000",
        },
        body: JSON.stringify({ barcode: "5391516590013" }),
      }),
      managerCookie,
      deps,
    );
    expect(badCsrf.status).toBe(403);

    const badUuid = await handleAdminEnrichmentDetailGet("not-a-uuid", managerCookie, deps);
    expect(badUuid.status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("forwards list filters, Idempotency-Key, review decisions, reject, and retry calls", async () => {
    const managerCookie = makeCookie("STORE_MANAGER");
    const fetchMock = vi.fn<typeof fetch>(async (input) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
      if (url.includes("/review")) {
        return Response.json({ id: ENRICHMENT_ID, status: "PARTIALLY_APPROVED", fields: [] });
      }
      if (url.includes("/reject")) {
        return Response.json({ id: ENRICHMENT_ID, status: "REJECTED", fields: [] });
      }
      if (url.includes("/retry")) {
        return Response.json({ id: ENRICHMENT_ID, status: "PENDING", fields: [] });
      }
      if (url.endsWith(`/enrichments/${ENRICHMENT_ID}`)) {
        return Response.json({ id: ENRICHMENT_ID, status: "PENDING", fields: [] });
      }
      if (url.includes("?status=PENDING")) {
        return Response.json({ items: [], total: 0, page: 1, page_size: 20 });
      }
      return Response.json({ id: ENRICHMENT_ID, status: "PENDING", fields: [] }, { status: 201 });
    });

    const deps = {
      apiBaseUrl: "http://localhost:8000",
      fetch: fetchMock,
      keyring: TEST_KEYRING,
      isProduction: false,
      nowMs: NOW_MS,
    };

    const listResp = await handleAdminEnrichmentsGet(
      new Request(
        "http://localhost:3000/api/admin/catalogue/enrichments?status=PENDING&market_relevance=IRISH_MARKET&search=539&page=1&page_size=20",
      ),
      managerCookie,
      deps,
    );
    expect(listResp.status).toBe(200);

    const postResp = await handleAdminEnrichmentsPost(
      new Request("http://localhost:3000/api/admin/catalogue/enrichments", {
        method: "POST",
        headers: {
          ...sameOriginHeaders(),
          "Idempotency-Key": "enrich-req-123",
        },
        body: JSON.stringify({ barcode: "5391516590013" }),
      }),
      managerCookie,
      deps,
    );
    expect(postResp.status).toBe(201);

    const reviewResp = await handleAdminEnrichmentReviewPost(
      new Request(`http://localhost:3000/api/admin/catalogue/enrichments/${ENRICHMENT_ID}/review`, {
        method: "POST",
        headers: sameOriginHeaders(),
        body: JSON.stringify({
          decisions: [{ field_name: "brand", decision: "APPROVE" }],
        }),
      }),
      ENRICHMENT_ID,
      managerCookie,
      deps,
    );
    expect(reviewResp.status).toBe(200);

    const rejectResp = await handleAdminEnrichmentRejectPost(
      new Request(`http://localhost:3000/api/admin/catalogue/enrichments/${ENRICHMENT_ID}/reject`, {
        method: "POST",
        headers: sameOriginHeaders(),
      }),
      ENRICHMENT_ID,
      managerCookie,
      deps,
    );
    expect(rejectResp.status).toBe(200);

    const retryResp = await handleAdminEnrichmentRetryPost(
      new Request(`http://localhost:3000/api/admin/catalogue/enrichments/${ENRICHMENT_ID}/retry`, {
        method: "POST",
        headers: sameOriginHeaders(),
      }),
      ENRICHMENT_ID,
      managerCookie,
      deps,
    );
    expect(retryResp.status).toBe(200);
  });
});
