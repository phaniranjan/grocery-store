import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import AccountNotificationsPage from "@/app/(storefront)/account/notifications/page";

let mockAuthStatus: "loading" | "guest" | "authenticated" = "authenticated";
const markSessionExpiredMock = vi.fn(async () => undefined);

vi.mock("@/components/storefront/cart-provider", () => ({
  useOptionalStorefrontCart: () => ({
    authStatus: mockAuthStatus,
    markSessionExpired: markSessionExpiredMock,
  }),
}));

describe("AccountNotificationsPage", () => {
  beforeEach(() => {
    mockAuthStatus = "authenticated";
    markSessionExpiredMock.mockClear();
    vi.restoreAllMocks();
  });

  it("gates unauthenticated guests to sign in with redirect next param", async () => {
    mockAuthStatus = "guest";
    render(<AccountNotificationsPage />);
    expect(screen.getByRole("heading", { name: /sign in to manage notifications/i })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /sign in/i })).toHaveAttribute(
      "href",
      "/account?next=%2Faccount%2Fnotifications",
    );
  });

  it("renders error state cleanly when BFF fails", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        return new Response(
          JSON.stringify({ error: { message: "Preferences service unavailable." } }),
          { status: 503, headers: { "Content-Type": "application/json" } },
        );
      }),
    );

    render(<AccountNotificationsPage />);
    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("Preferences service unavailable.");
    });
  });

  it("grants and withdraws marketing consent, updates preferences, and renders history", async () => {
    const user = userEvent.setup();
    let marketingConsent = false;
    let transactionalEnabled = true;

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";

      if (url === "/api/notifications/preferences" && method === "GET") {
        return new Response(
          JSON.stringify({
            customer_id: "11111111-1111-4111-8111-111111111111",
            transactional_email_enabled: transactionalEnabled,
            marketing_email_consent: marketingConsent,
            marketing_consent_granted_at: null,
            marketing_consent_withdrawn_at: null,
            marketing_consent_source: null,
            push_notifications_supported: false,
            updated_at: "2026-12-08T10:00:00Z",
            consent_history: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }

      if (url === "/api/notifications/consent" && method === "POST") {
        const body = JSON.parse(String(init?.body)) as { consent_granted: boolean };
        marketingConsent = body.consent_granted;
        return new Response(
          JSON.stringify({
            customer_id: "11111111-1111-4111-8111-111111111111",
            transactional_email_enabled: transactionalEnabled,
            marketing_email_consent: marketingConsent,
            marketing_consent_granted_at: "2026-12-08T10:05:00Z",
            marketing_consent_withdrawn_at: marketingConsent ? null : "2026-12-08T10:06:00Z",
            marketing_consent_source: "NOTIFICATIONS_PAGE",
            push_notifications_supported: false,
            updated_at: "2026-12-08T10:06:00Z",
            consent_history: [
              {
                id: "h1",
                consent_granted: marketingConsent,
                source: "NOTIFICATIONS_PAGE",
                recorded_at: "2026-12-08T10:06:00Z",
              },
            ],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }

      if (url === "/api/notifications/preferences" && method === "PATCH") {
        const body = JSON.parse(String(init?.body)) as { transactional_email_enabled?: boolean };
        if (typeof body.transactional_email_enabled === "boolean") {
          transactionalEnabled = body.transactional_email_enabled;
        }
        return new Response(
          JSON.stringify({
            customer_id: "11111111-1111-4111-8111-111111111111",
            transactional_email_enabled: transactionalEnabled,
            marketing_email_consent: marketingConsent,
            marketing_consent_granted_at: "2026-12-08T10:05:00Z",
            marketing_consent_withdrawn_at: "2026-12-08T10:06:00Z",
            marketing_consent_source: "NOTIFICATIONS_PAGE",
            push_notifications_supported: false,
            updated_at: "2026-12-08T10:07:00Z",
            consent_history: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }

      return new Response(
        JSON.stringify({
          items: [
            {
              id: "n1",
              category: "TRANSACTIONAL",
              channel: "EMAIL",
              event_type: "ORDER_CONFIRMED",
              order_id: "22222222-2222-4222-8222-222222222222",
              order_number: "GC-2026-0101",
              subject: "Payment received & order GC-2026-0101 confirmed",
              summary: "Thank you! Order GC-2026-0101 is confirmed for EUR 48.00.",
              status: "SENT",
              sent_at: "2026-12-08T10:01:00Z",
              created_at: "2026-12-08T10:00:00Z",
            },
          ],
          total: 1,
          limit: 15,
          offset: 0,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AccountNotificationsPage />);
    await waitFor(() => {
      expect(
        screen.getByText(/Payment received & order GC-2026-0101 confirmed/i),
      ).toBeInTheDocument();
    });

    await user.click(screen.getByRole("button", { name: /grant marketing consent/i }));
    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent(/marketing email consent granted/i);
    });

    await user.click(screen.getByRole("button", { name: /withdraw marketing consent/i }));
    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent(/marketing consent withdrawn/i);
    });
    expect(screen.getByLabelText(/transactional email notifications/i)).toBeChecked();

    await user.click(screen.getByLabelText(/transactional email notifications/i));
    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent(/paused/i);
    });
  });
});
