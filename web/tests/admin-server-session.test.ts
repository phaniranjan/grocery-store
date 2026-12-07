import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { getSessionCookieName, sealSessionCookie } from "@/lib/auth/session";
import {
  ADMIN_ONLY_ROLES,
  MANAGER_ROLES,
  PICKER_ROLES,
  STAFF_PORTAL_ROLES,
  type UserRole,
} from "@/lib/auth/roles";

const cookieStoreGetMock = vi.fn();

vi.mock("next/headers", () => ({
  cookies: async () => ({
    get: (name: string) => cookieStoreGetMock(name),
  }),
}));

import { getAdminSessionUser } from "@/lib/auth/server-session";

describe("getAdminSessionUser real role & cookie enforcement", () => {
  const originalBaseUrl = process.env.API_BASE_URL;

  beforeEach(() => {
    process.env.API_BASE_URL = "http://localhost:8000";
    cookieStoreGetMock.mockReset();
    vi.restoreAllMocks();
  });

  afterEach(() => {
    process.env.API_BASE_URL = originalBaseUrl;
  });

  function mockUserSession(role: UserRole, email = "staff@grocerystore.ie") {
    const nowSec = Math.floor(Date.now() / 1000);
    const cookieVal = sealSessionCookie({
      at: "valid-access-token",
      rt: "valid-refresh-token",
      exp: nowSec + 600,
      rexp: nowSec + 3600,
      role,
    });
    cookieStoreGetMock.mockImplementation((name: string) =>
      name === getSessionCookieName() ? { value: cookieVal } : undefined,
    );
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          id: "11111111-1111-1111-1111-111111111111",
          email,
          role,
          is_active: true,
          email_verified_at: null,
          created_at: "2026-12-03T10:00:00Z",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
  }

  it("enforces role boundaries for CUSTOMER, PICKER_STAFF, STORE_MANAGER, and ADMIN", async () => {
    mockUserSession("CUSTOMER", "shopper@grocerystore.ie");
    const customerRes = await getAdminSessionUser({ allowedRoles: STAFF_PORTAL_ROLES });
    expect(customerRes).toMatchObject({ status: "forbidden", reason: "not_staff" });

    mockUserSession("PICKER_STAFF", "picker@grocerystore.ie");
    expect(await getAdminSessionUser({ allowedRoles: PICKER_ROLES })).toMatchObject({
      status: "authenticated",
      user: { role: "PICKER_STAFF" },
    });

    mockUserSession("PICKER_STAFF", "picker@grocerystore.ie");
    expect(await getAdminSessionUser({ allowedRoles: MANAGER_ROLES })).toMatchObject({
      status: "forbidden",
      reason: "insufficient_role",
    });

    mockUserSession("PICKER_STAFF", "picker@grocerystore.ie");
    expect(await getAdminSessionUser({ allowedRoles: ADMIN_ONLY_ROLES })).toMatchObject({
      status: "forbidden",
      reason: "insufficient_role",
    });

    mockUserSession("STORE_MANAGER", "manager@grocerystore.ie");
    expect(await getAdminSessionUser({ allowedRoles: MANAGER_ROLES })).toMatchObject({
      status: "authenticated",
      user: { role: "STORE_MANAGER" },
    });

    mockUserSession("STORE_MANAGER", "manager@grocerystore.ie");
    expect(await getAdminSessionUser({ allowedRoles: ADMIN_ONLY_ROLES })).toMatchObject({
      status: "forbidden",
      reason: "insufficient_role",
    });

    mockUserSession("ADMIN", "admin@grocerystore.ie");
    expect(await getAdminSessionUser({ allowedRoles: ADMIN_ONLY_ROLES })).toMatchObject({
      status: "authenticated",
      user: { role: "ADMIN" },
    });
  });
});
