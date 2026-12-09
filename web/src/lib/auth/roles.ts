import type { components } from "@/lib/api/generated/schema";

export type UserRole = components["schemas"]["UserRole"];
export type AuthenticatedUser = components["schemas"]["AuthenticatedUserResponse"];

export const STAFF_PORTAL_ROLES: ReadonlySet<UserRole> = new Set([
  "PICKER_STAFF",
  "STORE_MANAGER",
  "ADMIN",
]);
export const PICKER_ROLES: ReadonlySet<UserRole> = new Set([
  "PICKER_STAFF",
  "STORE_MANAGER",
  "ADMIN",
]);
export const MANAGER_ROLES: ReadonlySet<UserRole> = new Set([
  "STORE_MANAGER",
  "ADMIN",
]);
export const ADMIN_ONLY_ROLES: ReadonlySet<UserRole> = new Set(["ADMIN"]);

export function isStaffPortalRole(role: UserRole): boolean {
  return STAFF_PORTAL_ROLES.has(role);
}

export function isManagerRole(role: UserRole): boolean {
  return MANAGER_ROLES.has(role);
}

export function isSystemAdminRole(role: UserRole): boolean {
  return ADMIN_ONLY_ROLES.has(role);
}

export function isAdminRole(role: UserRole): boolean {
  return isStaffPortalRole(role);
}

export function formatRoleLabel(role: UserRole): string {
  switch (role) {
    case "PICKER_STAFF":
      return "Picker Staff";
    case "STORE_MANAGER":
      return "Store Manager";
    case "ADMIN":
      return "System Admin";
    case "CUSTOMER":
      return "Customer";
  }
}

export interface AdminNavItem {
  id: string;
  label: string;
  href: string;
  description: string;
  allowedRoles: ReadonlySet<UserRole>;
  implemented: boolean;
  readOnlyForPicker?: boolean;
}

export const ADMIN_NAV_ITEMS: readonly AdminNavItem[] = [
  {
    id: "dashboard",
    label: "Dashboard",
    href: "/admin",
    description: "Role overview and operational modules",
    allowedRoles: STAFF_PORTAL_ROLES,
    implemented: true,
  },
  {
    id: "orders",
    label: "Orders",
    href: "/admin/orders",
    description: "Order lookup, picking, substitutions, packing, and store cancellations",
    allowedRoles: STAFF_PORTAL_ROLES,
    implemented: true,
  },
  {
    id: "catalogue",
    label: "Catalogue",
    href: "/admin/catalogue",
    description: "Categories, products, retail pricing, VAT categories, and product imagery",
    allowedRoles: MANAGER_ROLES,
    implemented: true,
  },
  {
    id: "inventory",
    label: "Inventory",
    href: "/admin/inventory",
    description: "Live stock balances, adjustments, and stock-take imports",
    allowedRoles: STAFF_PORTAL_ROLES,
    implemented: true,
    readOnlyForPicker: true,
  },
  {
    id: "purchasing",
    label: "Purchasing",
    href: "/admin/purchasing",
    description: "Suppliers, purchase orders, goods receiving, and low-stock replenishment",
    allowedRoles: MANAGER_ROLES,
    implemented: true,
  },
  {
    id: "fulfilment",
    label: "Fulfilment",
    href: "/admin/fulfilment",
    description: "Delivery manifests, Click & Collect staging desk, and slot capacity",
    allowedRoles: STAFF_PORTAL_ROLES,
    implemented: true,
  },
  {
    id: "promotions",
    label: "Promotions",
    href: "/admin/promotions",
    description: "Promotional campaigns, discount rules, vouchers, and redemption ledgers",
    allowedRoles: MANAGER_ROLES,
    implemented: true,
  },
  {
    id: "loyalty",
    label: "Loyalty",
    href: "/admin/loyalty",
    description: "Customer loyalty points rules, balances, and audited adjustments",
    allowedRoles: MANAGER_ROLES,
    implemented: true,
  },
  {
    id: "notifications",
    label: "Notifications",
    href: "/admin/notifications",
    description: "Transactional and marketing email delivery status, failures, and retries",
    allowedRoles: MANAGER_ROLES,
    implemented: true,
  },
  {
    id: "refunds",
    label: "Refunds",
    href: "/admin/refunds",
    description: "Customer refund approvals, physical returns, and Stripe reconciliation",
    allowedRoles: MANAGER_ROLES,
    implemented: true,
  },
  {
    id: "reports",
    label: "Reports",
    href: "/admin/reports",
    description: "Low-stock replenishment, daily sales, Irish VAT/DRS summaries, and reconciliation",
    allowedRoles: MANAGER_ROLES,
    implemented: true,
  },
  {
    id: "staff",
    label: "Staff Management",
    href: "/admin/staff",
    description: "Staff accounts, role assignments, and access governance",
    allowedRoles: ADMIN_ONLY_ROLES,
    implemented: false,
  },
  {
    id: "settings",
    label: "Settings",
    href: "/admin/settings",
    description: "Store configuration, operational rules, and audit settings",
    allowedRoles: ADMIN_ONLY_ROLES,
    implemented: false,
  },
];

export function getPermittedAdminNavItems(role: UserRole): readonly AdminNavItem[] {
  return ADMIN_NAV_ITEMS.filter((item) => item.allowedRoles.has(role));
}

export function resolveSafeAdminNextPath(
  rawNext: string | null | undefined,
  fallback = "/admin",
): string {
  if (!rawNext) {
    return fallback;
  }
  const trimmed = rawNext.trim();
  if (!trimmed.startsWith("/admin")) {
    return fallback;
  }
  if (trimmed.startsWith("//") || trimmed.includes("\\")) {
    return fallback;
  }
  if (/[\u0000-\u001F\u007F]/.test(trimmed)) {
    return fallback;
  }
  const pathWithoutQuery = trimmed.split(/[?#]/, 1)[0] ?? "";
  if (pathWithoutQuery !== "/admin" && !pathWithoutQuery.startsWith("/admin/")) {
    return fallback;
  }
  if (pathWithoutQuery === "/admin/login" || pathWithoutQuery.startsWith("/admin/login/")) {
    return fallback;
  }
  return trimmed;
}

