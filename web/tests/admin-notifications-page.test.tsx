import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import AdminNotificationsPage from "@/app/(admin)/admin/notifications/page";
import { AdminNotificationsWorkspace } from "@/components/admin/notifications/admin-notifications-workspace";
import type { UserRole } from "@/lib/auth/roles";

const getAdminSessionUserMock = vi.fn();

vi.mock("next/navigation", () => ({
  redirect: vi.fn(),
  usePathname: () => "/admin/notifications",
  useRouter: () => ({
    push: vi.fn(),
    replace: vi.fn(),
    refresh: vi.fn(),
  }),
}));

vi.mock("@/lib/auth/server-session", () => ({
  getAdminSessionUser: (options?: { allowedRoles?: ReadonlySet<UserRole> }) =>
    getAdminSessionUserMock(options),
}));

const NOTIF_ID = "11111111-1111-4111-8111-111111111111";

describe("AdminNotificationsPage and AdminNotificationsWorkspace", () => {
  beforeEach(() => {
    getAdminSessionUserMock.mockReset();
    vi.restoreAllMocks();
  });

  it("denies PICKER_STAFF on /admin/notifications", async () => {
    getAdminSessionUserMock.mockResolvedValueOnce({
      status: "forbidden",
      reason: "insufficient_role",
      user: {
        id: "p1",
        email: "picker@grocerystore.ie",
        role: "PICKER_STAFF",
        is_active: true,
        email_verified_at: null,
        created_at: "2026-12-08T10:00:00Z",
      },
    });

    const ui = await AdminNotificationsPage();
    render(ui);
    expect(screen.getByRole("heading", { name: /access denied/i })).toBeInTheDocument();
  });

  it("lists dead-letter notifications, inspects failed attempts, and triggers retry", async () => {
    const user = userEvent.setup();
    let currentStatus = "DEAD_LETTER";

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";

      if (url.startsWith("/api/admin/notifications?") && method === "GET") {
        return new Response(
          JSON.stringify({
            items: [
              {
                id: NOTIF_ID,
                category: "TRANSACTIONAL",
                channel: "EMAIL",
                event_type: "ORDER_CONFIRMED",
                order_number: "GC-2026-FAIL",
                recipient_domain: "grocerystore.ie",
                subject: "Payment received & order GC-2026-FAIL confirmed",
                status: currentStatus,
                attempts: 5,
                last_error: "Simulated SMTP timeout",
                created_at: "2026-12-08T10:00:00Z",
                updated_at: "2026-12-08T10:05:00Z",
                can_retry: currentStatus === "DEAD_LETTER",
              },
            ],
            total: 1,
            limit: 25,
            offset: 0,
            pending_count: currentStatus === "PENDING" ? 1 : 0,
            sent_count: 2,
            failed_count: 0,
            dead_letter_count: currentStatus === "DEAD_LETTER" ? 1 : 0,
            skipped_count: 1,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }

      if (url === `/api/admin/notifications/${NOTIF_ID}` && method === "GET") {
        return new Response(
          JSON.stringify({
            id: NOTIF_ID,
            category: "TRANSACTIONAL",
            channel: "EMAIL",
            event_type: "ORDER_CONFIRMED",
            order_number: "GC-2026-FAIL",
            recipient_domain: "grocerystore.ie",
            subject: "Payment received & order GC-2026-FAIL confirmed",
            summary: "Order confirmed.",
            status: currentStatus,
            attempts: 5,
            last_error: "Simulated SMTP timeout",
            created_at: "2026-12-08T10:00:00Z",
            updated_at: "2026-12-08T10:05:00Z",
            can_retry: currentStatus === "DEAD_LETTER",
            outbox_status: currentStatus,
            outbox_attempts: 5,
            outbox_max_attempts: 5,
            delivery_attempts: [
              {
                id: "a1",
                attempt_number: 1,
                provider_name: "logging",
                status: "FAILED",
                error_message: "Simulated SMTP timeout",
                attempted_at: "2026-12-08T10:01:00Z",
              },
            ],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }

      if (url === `/api/admin/notifications/${NOTIF_ID}/retry` && method === "POST") {
        currentStatus = "PENDING";
        return new Response(
          JSON.stringify({
            requeued: true,
            notification: {
              id: NOTIF_ID,
              category: "TRANSACTIONAL",
              channel: "EMAIL",
              event_type: "ORDER_CONFIRMED",
              order_number: "GC-2026-FAIL",
              recipient_domain: "grocerystore.ie",
              subject: "Payment received & order GC-2026-FAIL confirmed",
              summary: "Order confirmed.",
              status: "PENDING",
              attempts: 5,
              created_at: "2026-12-08T10:00:00Z",
              updated_at: "2026-12-08T10:10:00Z",
              can_retry: false,
              outbox_status: "PENDING",
              outbox_attempts: 5,
              outbox_max_attempts: 10,
              delivery_attempts: [],
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }

      throw new Error(`Unexpected request ${method} ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AdminNotificationsWorkspace />);
    await waitFor(() => {
      expect(screen.getByText("GC-2026-FAIL")).toBeInTheDocument();
    });

    await user.click(screen.getByRole("button", { name: /^inspect$/i }));
    await waitFor(() => {
      expect(screen.getByText(/notification detail: order_confirmed/i)).toBeInTheDocument();
    });

    await user.click(screen.getByRole("button", { name: /^retry$/i }));
    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent(/requeued/i);
    });
  });
});
