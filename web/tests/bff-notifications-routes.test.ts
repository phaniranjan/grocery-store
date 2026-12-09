import { describe, expect, it, vi } from "vitest";
import { sealSessionCookie } from "@/lib/auth/session";
import {
  handleAdminNotificationDetailGet,
  handleAdminNotificationRetryPost,
  handleAdminNotificationsGet,
  handleCustomerMarketingConsentPost,
  handleCustomerNotificationHistoryGet,
  handleCustomerNotificationPreferencesGet,
  handleCustomerNotificationPreferencesPatch,
} from "@/lib/notifications/bff-handlers";

const TEST_KEYRING = {
  activeVersion: "v1",
  keys: { v1: "test-web-session-secret-at-least-32-chars!!" },
};

const NOW_MS = Date.UTC(2026, 11, 8, 10, 0, 0);
const NOW_SEC = Math.floor(NOW_MS / 1000);
const NOTIF_ID = "11111111-1111-4111-8111-111111111111";

function makeCookie(role: "CUSTOMER" | "PICKER_STAFF" | "STORE_MANAGER" | "ADMIN"): string {
  return sealSessionCookie(
    {
      at: "access-token-1",
      rt: "refresh-token-1",
      exp: NOW_SEC + 600,
      rexp: NOW_SEC + 86400,
      role,
    },
    { keyring: TEST_KEYRING },
  );
}

describe("BFF notification handlers", () => {
  it("rejects unauthenticated requests and CSRF origin mismatches", async () => {
    expect(
      (
        await handleCustomerNotificationPreferencesGet(undefined, {
          keyring: TEST_KEYRING,
          nowMs: NOW_MS,
          isProduction: false,
        })
      ).status,
    ).toBe(401);

    const customerCookie = makeCookie("CUSTOMER");
    const csrfBlocked = await handleCustomerMarketingConsentPost(
      new Request("http://localhost:3000/api/notifications/consent", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "https://evil.example",
        },
        body: JSON.stringify({ consent_granted: true }),
      }),
      customerCookie,
      { keyring: TEST_KEYRING, nowMs: NOW_MS, isProduction: false },
    );
    expect(csrfBlocked.status).toBe(403);

    const patchCsrfBlocked = await handleCustomerNotificationPreferencesPatch(
      new Request("http://localhost:3000/api/notifications/preferences", {
        method: "PATCH",
        headers: {
          "Content-Type": "application/json",
          Origin: "https://evil.example",
        },
        body: JSON.stringify({ transactional_email_enabled: false }),
      }),
      customerCookie,
      { keyring: TEST_KEYRING, nowMs: NOW_MS, isProduction: false },
    );
    expect(patchCsrfBlocked.status).toBe(403);
  });

  it("proxies customer preferences, consent updates, and filtered history", async () => {
    const customerCookie = makeCookie("CUSTOMER");
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input instanceof Request ? input.url : input.toString();
      if (url.endsWith("/api/v1/notifications/preferences")) {
        return new Response(
          JSON.stringify({
            customer_id: NOTIF_ID,
            transactional_email_enabled: true,
            marketing_email_consent: true,
            consent_history: [],
            updated_at: "2026-12-08T10:00:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/notifications/consent")) {
        return new Response(
          JSON.stringify({
            customer_id: NOTIF_ID,
            transactional_email_enabled: true,
            marketing_email_consent: false,
            consent_history: [],
            updated_at: "2026-12-08T10:05:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({ items: [], total: 0, limit: 20, offset: 0 }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });

    const prefsResp = await handleCustomerNotificationPreferencesPatch(
      new Request("http://localhost:3000/api/notifications/preferences", {
        method: "PATCH",
        headers: {
          "Content-Type": "application/json",
          Origin: "http://localhost:3000",
        },
        body: JSON.stringify({ marketing_email_consent: true }),
      }),
      customerCookie,
      {
        keyring: TEST_KEYRING,
        nowMs: NOW_MS,
        isProduction: false,
        fetch: fetchMock as unknown as typeof fetch,
      },
    );
    expect(prefsResp.status).toBe(200);

    const consentResp = await handleCustomerMarketingConsentPost(
      new Request("http://localhost:3000/api/notifications/consent", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "http://localhost:3000",
        },
        body: JSON.stringify({ consent_granted: false, source: "NOTIFICATIONS_PAGE" }),
      }),
      customerCookie,
      {
        keyring: TEST_KEYRING,
        nowMs: NOW_MS,
        isProduction: false,
        fetch: fetchMock as unknown as typeof fetch,
      },
    );
    expect(consentResp.status).toBe(200);

    const histResp = await handleCustomerNotificationHistoryGet(
      new Request("http://localhost:3000/api/notifications/history?category=TRANSACTIONAL"),
      customerCookie,
      {
        keyring: TEST_KEYRING,
        nowMs: NOW_MS,
        isProduction: false,
        fetch: fetchMock as unknown as typeof fetch,
      },
    );
    expect(histResp.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("enforces STORE_MANAGER+ RBAC on admin notifications and validates UUID + CSRF", async () => {
    const pickerCookie = makeCookie("PICKER_STAFF");
    expect(
      (
        await handleAdminNotificationsGet(
          new Request("http://localhost:3000/api/admin/notifications"),
          pickerCookie,
          { keyring: TEST_KEYRING, nowMs: NOW_MS, isProduction: false },
        )
      ).status,
    ).toBe(403);

    expect(
      (
        await handleAdminNotificationRetryPost(
          NOTIF_ID,
          new Request(`http://localhost:3000/api/admin/notifications/${NOTIF_ID}/retry`, {
            method: "POST",
            headers: { Origin: "http://localhost:3000" },
          }),
          pickerCookie,
          { keyring: TEST_KEYRING, nowMs: NOW_MS, isProduction: false },
        )
      ).status,
    ).toBe(403);

    const mgrCookie = makeCookie("STORE_MANAGER");
    expect(
      (
        await handleAdminNotificationDetailGet("not-a-uuid", mgrCookie, {
          keyring: TEST_KEYRING,
          nowMs: NOW_MS,
          isProduction: false,
        })
      ).status,
    ).toBe(400);

    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({ requeued: true, notification: { id: NOTIF_ID, status: "PENDING" } }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });
    const retryOk = await handleAdminNotificationRetryPost(
      NOTIF_ID,
      new Request(`http://localhost:3000/api/admin/notifications/${NOTIF_ID}/retry`, {
        method: "POST",
        headers: { Origin: "http://localhost:3000" },
      }),
      mgrCookie,
      {
        keyring: TEST_KEYRING,
        nowMs: NOW_MS,
        isProduction: false,
        fetch: fetchMock as unknown as typeof fetch,
      },
    );
    expect(retryOk.status).toBe(200);
  });
});
