import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AdminLogoutButton } from "@/components/admin/admin-logout-button";
import { AdminSessionRecovery } from "@/components/admin/admin-session-recovery";

const pushMock = vi.fn();
const replaceMock = vi.fn();
const refreshMock = vi.fn();

vi.mock("next/navigation", () => ({
  useRouter: () => ({
    push: pushMock,
    replace: replaceMock,
    refresh: refreshMock,
  }),
}));

describe("AdminSessionRecovery", () => {
  beforeEach(() => {
    pushMock.mockReset();
    replaceMock.mockReset();
    refreshMock.mockReset();
    vi.restoreAllMocks();
  });

  it("refreshes the session via POST /api/auth/refresh and refreshes router on success", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(JSON.stringify({ user: { email: "admin@grocerystore.ie", role: "ADMIN" } }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    render(<AdminSessionRecovery />);

    await waitFor(() => {
      expect(refreshMock).toHaveBeenCalledTimes(1);
    });
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/auth/refresh",
      expect.objectContaining({
        method: "POST",
        credentials: "same-origin",
      }),
    );
  });

  it("redirects to /admin/login?reason=session_expired when refresh fails", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          error: { code: "REFRESH_TOKEN_REUSED", message: "Session revoked." },
        }),
        { status: 401, headers: { "Content-Type": "application/json" } },
      ),
    );

    render(<AdminSessionRecovery />);

    await waitFor(() => {
      expect(replaceMock).toHaveBeenCalledWith("/admin/login?reason=session_expired");
    });
  });

  it("preserves safe nextPath on redirect when session recovery fails on a subpage", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          error: { code: "SESSION_EXPIRED", message: "Expired." },
        }),
        { status: 401, headers: { "Content-Type": "application/json" } },
      ),
    );

    render(<AdminSessionRecovery nextPath="/admin/orders" />);

    await waitFor(() => {
      expect(replaceMock).toHaveBeenCalledWith(
        "/admin/login?reason=session_expired&next=%2Fadmin%2Forders",
      );
    });
  });
});

describe("AdminLogoutButton", () => {
  beforeEach(() => {
    pushMock.mockReset();
    replaceMock.mockReset();
    refreshMock.mockReset();
    vi.restoreAllMocks();
  });

  it("calls POST /api/auth/logout and redirects to /admin/login?reason=signed_out", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    const user = userEvent.setup();
    render(<AdminLogoutButton />);

    await user.click(screen.getByRole("button", { name: /sign out/i }));

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/auth/logout",
      expect.objectContaining({
        method: "POST",
        credentials: "same-origin",
      }),
    );
    expect(pushMock).toHaveBeenCalledWith("/admin/login?reason=signed_out");
    expect(refreshMock).toHaveBeenCalledTimes(1);
  });
});
