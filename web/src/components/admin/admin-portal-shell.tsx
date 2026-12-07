"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState, type ReactNode } from "react";
import { AdminLogoutButton } from "@/components/admin/admin-logout-button";
import { Badge } from "@/components/ui/badge";
import {
  formatRoleLabel,
  getPermittedAdminNavItems,
  type AdminNavItem,
  type AuthenticatedUser,
} from "@/lib/auth/roles";

function NavIcon({ id, active }: { id: string; active: boolean }) {
  const cls = `h-4 w-4 shrink-0 ${active ? "text-brand-700" : "text-stone-500"}`;
  switch (id) {
    case "dashboard":
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75} aria-hidden="true" className={cls}>
          <rect x="3" y="3" width="7" height="9" rx="1.5" />
          <rect x="14" y="3" width="7" height="5" rx="1.5" />
          <rect x="14" y="12" width="7" height="9" rx="1.5" />
          <rect x="3" y="16" width="7" height="5" rx="1.5" />
        </svg>
      );
    case "orders":
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75} aria-hidden="true" className={cls}>
          <path strokeLinecap="round" strokeLinejoin="round" d="M9 5H7a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2h-2" />
          <rect x="9" y="3" width="6" height="4" rx="1" />
          <path strokeLinecap="round" d="M9 12h6M9 16h4" />
        </svg>
      );
    case "inventory":
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75} aria-hidden="true" className={cls}>
          <path strokeLinecap="round" strokeLinejoin="round" d="M21 8.5 12 13 3 8.5M21 8.5 12 4 3 8.5m18 0v7L12 20l-9-4.5v-7" />
        </svg>
      );
    case "fulfilment":
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75} aria-hidden="true" className={cls}>
          <path strokeLinecap="round" strokeLinejoin="round" d="M3 6h11v9H3zM14 9h4l3 3v3h-7V9z" />
          <circle cx="7" cy="17.5" r="2" />
          <circle cx="17.5" cy="17.5" r="2" />
        </svg>
      );
    default:
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75} aria-hidden="true" className={cls}>
          <circle cx="12" cy="12" r="8" />
          <path strokeLinecap="round" d="M12 8v4l2.5 2.5" />
        </svg>
      );
  }
}

function isNavItemActive(pathname: string, item: AdminNavItem): boolean {
  if (item.href === "/admin") {
    return pathname === "/admin";
  }
  return pathname === item.href || pathname.startsWith(`${item.href}/`);
}

export interface AdminPortalShellProps {
  user: AuthenticatedUser;
  children: ReactNode;
}

export function AdminPortalShell({ user, children }: AdminPortalShellProps) {
  const pathname = usePathname() ?? "";
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const permittedNavItems = getPermittedAdminNavItems(user.role);
  const roleLabel = formatRoleLabel(user.role);

  return (
    <div className="min-h-screen bg-stone-50 text-stone-900">
      <header className="sticky top-0 z-30 border-b border-stone-200 bg-white/95 backdrop-blur">
        <div className="mx-auto flex max-w-7xl items-center justify-between gap-3 px-4 py-3 sm:px-6 lg:px-8">
          <div className="flex items-center gap-3">
            <button
              type="button"
              aria-label="Toggle operations navigation"
              aria-expanded={mobileNavOpen}
              aria-controls="admin-sidebar-nav"
              onClick={() => setMobileNavOpen((prev) => !prev)}
              className="inline-flex h-10 w-10 items-center justify-center rounded-lg border border-stone-300 bg-white text-stone-700 hover:bg-stone-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 lg:hidden"
            >
              {mobileNavOpen ? (
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} aria-hidden="true" className="h-5 w-5">
                  <path strokeLinecap="round" d="M6 6l12 12M18 6L6 18" />
                </svg>
              ) : (
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} aria-hidden="true" className="h-5 w-5">
                  <path strokeLinecap="round" d="M4 7h16M4 12h16M4 17h16" />
                </svg>
              )}
            </button>
            <Link
              href="/admin"
              className="flex items-center gap-2.5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2"
            >
              <span className="inline-flex h-9 w-9 items-center justify-center rounded-xl bg-brand-700 text-sm font-bold text-white shadow-sm">
                GS
              </span>
              <span className="flex flex-col">
                <span className="text-sm font-bold tracking-tight text-stone-900 sm:text-base">
                  Grocery Store
                </span>
                <span className="text-xs font-medium text-brand-700">Operations Portal</span>
              </span>
            </Link>
          </div>

          <div className="flex flex-wrap items-center justify-end gap-2 sm:gap-3">
            <div className="hidden items-center gap-2 sm:flex">
              <Badge tone="brand">{roleLabel}</Badge>
              <span className="max-w-[210px] truncate text-sm font-medium text-stone-700">
                {user.email}
              </span>
            </div>
            <Link
              href="/"
              className="inline-flex min-h-10 items-center justify-center rounded-lg border border-stone-300 bg-white px-3.5 py-2 text-sm font-medium text-stone-800 hover:bg-stone-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2"
            >
              View Storefront
            </Link>
            <AdminLogoutButton />
          </div>
        </div>
      </header>

      <div className="mx-auto flex max-w-7xl flex-col gap-6 px-4 py-6 sm:px-6 lg:flex-row lg:px-8 lg:py-8">
        <aside
          id="admin-sidebar-nav"
          className={`w-full shrink-0 lg:block lg:w-64 ${mobileNavOpen ? "block" : "hidden"}`}
        >
          <div className="rounded-2xl border border-stone-200 bg-white p-3.5 shadow-sm">
            <div className="mb-3 border-b border-stone-100 px-2 pb-3 sm:hidden">
              <Badge tone="brand">{roleLabel}</Badge>
              <p className="mt-1.5 truncate text-xs font-medium text-stone-700">{user.email}</p>
            </div>

            <nav aria-label="Operations navigation" className="space-y-1">
              {permittedNavItems.map((item) => {
                const active = isNavItemActive(pathname, item);
                const isPickerReadOnly =
                  user.role === "PICKER_STAFF" && Boolean(item.readOnlyForPicker);

                return (
                  <Link
                    key={item.id}
                    href={item.href}
                    aria-current={active ? "page" : undefined}
                    onClick={() => setMobileNavOpen(false)}
                    className={`flex min-h-11 items-center justify-between gap-2 rounded-xl px-3 py-2 text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 ${
                      active
                        ? "border border-brand-600/20 bg-brand-50 font-semibold text-brand-900"
                        : "text-stone-700 hover:bg-stone-100 hover:text-stone-900"
                    }`}
                  >
                    <span className="flex items-center gap-2.5">
                      <NavIcon id={item.id} active={active} />
                      <span>{item.label}</span>
                    </span>
                    {isPickerReadOnly ? (
                      <span className="rounded-full bg-stone-100 px-2 py-0.5 text-[11px] font-medium text-stone-700">
                        Read-only
                      </span>
                    ) : null}
                  </Link>
                );
              })}
            </nav>
          </div>
        </aside>

        <main id="main-content" className="min-w-0 flex-1">
          {children}
        </main>
      </div>
    </div>
  );
}
