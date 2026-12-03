import type { components } from "@/lib/api/generated/schema";

export type UserRole = components["schemas"]["UserRole"];
export type AuthenticatedUser = components["schemas"]["AuthenticatedUserResponse"];

const ADMIN_ROLES: ReadonlySet<UserRole> = new Set(["STORE_MANAGER", "ADMIN"]);

export function isAdminRole(role: UserRole): boolean {
  return ADMIN_ROLES.has(role);
}
