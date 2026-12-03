import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import AdminHomePage from "@/app/(admin)/admin/page";

const redirectMock = vi.fn((target: string) => {
  throw new Error(`NEXT_REDIRECT:${target}`);
});
const getAdminSessionUserMock = vi.fn();

vi.mock("next/navigation", () => ({
  redirect: (target: string) => redirectMock(target),
  useRouter: () => ({
    push: vi.fn(),
    replace: vi.fn(),
    refresh: vi.fn(),
  }),
}));

vi.mock("@/lib/auth/server-session", () => ({
  getAdminSessionUser: () => getAdminSessionUserMock(),
}));

describe("AdminHomePage role and session enforcement", () => {
  beforeEach(() => {
    redirectMock.mockClear();
    getAdminSessionUserMock.mockReset();
  });

  it("redirects unauthenticated visitors to /admin/login", async () => {
    getAdminSessionUserMock.mockResolvedValueOnce({ status: "unauthenticated" });

    await expect(AdminHomePage()).rejects.toThrow("NEXT_REDIRECT:/admin/login");
    expect(redirectMock).toHaveBeenCalledWith("/admin/login");
  });

  it("renders access denied for authenticated users lacking STORE_MANAGER or ADMIN role", async () => {
    getAdminSessionUserMock.mockResolvedValueOnce({
      status: "forbidden",
      user: {
        id: "33333333-3333-3333-3333-333333333333",
        email: "picker@grocerystore.ie",
        role: "PICKER_STAFF",
        is_active: true,
        email_verified_at: null,
        created_at: "2026-12-03T10:00:00Z",
      },
    });

    const ui = await AdminHomePage();
    render(ui);

    expect(screen.getByRole("heading", { name: /access denied/i })).toBeInTheDocument();
    expect(screen.getByText(/STORE_MANAGER or ADMIN role/i)).toBeInTheDocument();
  });

  it("renders authenticated operations portal for STORE_MANAGER or ADMIN", async () => {
    getAdminSessionUserMock.mockResolvedValueOnce({
      status: "authenticated",
      user: {
        id: "44444444-4444-4444-4444-444444444444",
        email: "admin@grocerystore.ie",
        role: "ADMIN",
        is_active: true,
        email_verified_at: null,
        created_at: "2026-12-03T10:00:00Z",
      },
    });

    const ui = await AdminHomePage();
    render(ui);

    expect(
      screen.getByRole("heading", { name: /grocery store admin & picking portal/i }),
    ).toBeInTheDocument();
    expect(screen.getByText("admin@grocerystore.ie")).toBeInTheDocument();
    expect(screen.getByText("ADMIN")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /sign out/i })).toBeInTheDocument();
  });

  it("renders session recovery component when access token expired during valid refresh window", async () => {
    getAdminSessionUserMock.mockResolvedValueOnce({ status: "needs_refresh" });
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(JSON.stringify({ user: { role: "ADMIN" } }), { status: 200 }),
    );

    const ui = await AdminHomePage();
    render(ui);

    expect(screen.getByText(/refreshing your admin session/i)).toBeInTheDocument();
  });
});
