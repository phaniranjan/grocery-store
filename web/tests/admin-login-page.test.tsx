import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AdminLoginForm } from "@/components/admin/admin-login-form";
import { resolveSafeAdminNextPath } from "@/lib/auth/roles";

const pushMock = vi.fn();
const refreshMock = vi.fn();

vi.mock("next/navigation", () => ({
  useRouter: () => ({
    push: pushMock,
    refresh: refreshMock,
  }),
}));

describe("AdminLoginForm", () => {
  beforeEach(() => {
    pushMock.mockReset();
    refreshMock.mockReset();
    vi.restoreAllMocks();
  });

  it("renders accessible email and password fields and validates empty input", async () => {
    const user = userEvent.setup();
    render(<AdminLoginForm />);

    const emailInput = screen.getByLabelText(/work email/i);
    const passwordInput = screen.getByLabelText(/password/i);
    expect(emailInput).toHaveAttribute("type", "email");
    expect(emailInput).toHaveAttribute("autocomplete", "email");
    expect(passwordInput).toHaveAttribute("type", "password");
    expect(passwordInput).toHaveAttribute("autocomplete", "current-password");

    await user.click(screen.getByRole("button", { name: /sign in to admin portal/i }));
    expect(screen.getByRole("alert")).toHaveTextContent(
      /enter both your work email and password/i,
    );
  });

  it("submits credentials to /api/auth/login and navigates to /admin on success", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          user: {
            id: "11111111-1111-1111-1111-111111111111",
            email: "manager@grocerystore.ie",
            role: "STORE_MANAGER",
          },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );

    const user = userEvent.setup();
    render(<AdminLoginForm />);

    await user.type(screen.getByLabelText(/work email/i), "manager@grocerystore.ie");
    await user.type(screen.getByLabelText(/password/i), "StrongPassword123!");
    await user.click(screen.getByRole("button", { name: /sign in to admin portal/i }));

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/auth/login",
      expect.objectContaining({
        method: "POST",
        credentials: "same-origin",
      }),
    );
    expect(pushMock).toHaveBeenCalledWith("/admin");
    expect(refreshMock).toHaveBeenCalledTimes(1);
  });

  it("displays BFF error messages for invalid credentials, rate limits, and role denial", async () => {
    const errors = [
      { status: 401, code: "INVALID_CREDENTIALS", message: "Invalid email or password." },
      { status: 403, code: "ADMIN_ROLE_REQUIRED", message: "Store Manager or Admin role required." },
      { status: 429, code: "RATE_LIMIT_EXCEEDED", message: "Too many sign-in attempts." },
    ];

    for (const err of errors) {
      vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
        new Response(JSON.stringify({ error: err }), {
          status: err.status,
          headers: { "Content-Type": "application/json" },
        }),
      );

      const user = userEvent.setup();
      const { unmount } = render(<AdminLoginForm />);

      await user.type(screen.getByLabelText(/work email/i), "staff@grocerystore.ie");
      await user.type(screen.getByLabelText(/password/i), "Password123!");
      await user.click(screen.getByRole("button", { name: /sign in to admin portal/i }));

      expect(screen.getByRole("alert")).toHaveTextContent(err.message);
      unmount();
    }
  });

  it("displays a clear error when the BFF request fails over the network", async () => {
    vi.spyOn(globalThis, "fetch").mockRejectedValueOnce(new TypeError("Network error"));

    const user = userEvent.setup();
    render(<AdminLoginForm />);

    await user.type(screen.getByLabelText(/work email/i), "manager@grocerystore.ie");
    await user.type(screen.getByLabelText(/password/i), "Password123!");
    await user.click(screen.getByRole("button", { name: /sign in to admin portal/i }));

    expect(screen.getByRole("alert")).toHaveTextContent(/unable to sign in/i);
  });

  it("navigates to safe internal nextPath after login and sanitizes unsafe targets", async () => {
    expect(resolveSafeAdminNextPath("/admin/orders?tab=picking")).toBe("/admin/orders?tab=picking");
    expect(resolveSafeAdminNextPath("https://evil.example/admin")).toBe("/admin");
    expect(resolveSafeAdminNextPath("//evil.example/admin")).toBe("/admin");
    expect(resolveSafeAdminNextPath("/catalogue")).toBe("/admin");
    expect(resolveSafeAdminNextPath("/admin/login?reason=signed_out")).toBe("/admin");

    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            user: {
              id: "22222222-2222-2222-2222-222222222222",
              email: "picker@grocerystore.ie",
              role: "PICKER_STAFF",
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            user: {
              id: "22222222-2222-2222-2222-222222222222",
              email: "picker@grocerystore.ie",
              role: "PICKER_STAFF",
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );

    const user = userEvent.setup();
    const { rerender } = render(<AdminLoginForm nextPath="/admin/orders?tab=picking" />);

    await user.type(screen.getByLabelText(/work email/i), "picker@grocerystore.ie");
    await user.type(screen.getByLabelText(/password/i), "PickerPass123!");
    await user.click(screen.getByRole("button", { name: /sign in to admin portal/i }));

    expect(pushMock).toHaveBeenCalledWith("/admin/orders?tab=picking");

    pushMock.mockReset();
    rerender(<AdminLoginForm nextPath="https://evil.example/phish" />);
    await user.click(screen.getByRole("button", { name: /sign in to admin portal/i }));

    expect(pushMock).toHaveBeenCalledWith("/admin");
  });
});
