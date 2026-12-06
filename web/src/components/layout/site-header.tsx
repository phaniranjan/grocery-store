import Link from "next/link";
import { CartHeaderBadge } from "@/components/storefront/cart-header-badge";
import { Badge } from "@/components/ui/badge";

export interface SiteHeaderProps {
  variant: "storefront" | "admin";
}

export function SiteHeader({ variant }: SiteHeaderProps) {
  const isAdmin = variant === "admin";

  return (
    <header className="sticky top-0 z-20 border-b border-stone-200 bg-white/95 backdrop-blur">
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:absolute focus:left-4 focus:top-3 focus:z-30 focus:rounded-md focus:bg-brand-600 focus:px-3 focus:py-2 focus:text-sm focus:font-semibold focus:text-white"
      >
        Skip to content
      </a>

      <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-x-4 gap-y-2.5 px-4 py-3 sm:px-6 lg:px-8">
        <div className="flex items-center gap-3">
          <Link
            href="/"
            className="flex items-center gap-2.5 rounded-lg text-lg font-bold tracking-tight text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2"
          >
            <span
              aria-hidden="true"
              className="flex h-9 w-9 items-center justify-center rounded-xl bg-brand-600 text-sm font-bold text-white"
            >
              GS
            </span>
            <span>Grocery Store</span>
          </Link>
          {isAdmin ? <Badge tone="amber">Operations Portal</Badge> : null}
        </div>

        {!isAdmin ? (
          <form
            role="search"
            aria-label="Catalogue search"
            action="/catalogue"
            method="get"
            className="order-last w-full lg:order-none lg:mx-2 lg:max-w-md lg:flex-1"
          >
            <div className="relative">
              <label htmlFor="header-catalogue-search" className="sr-only">
                Search catalogue
              </label>
              <input
                id="header-catalogue-search"
                type="search"
                name="q"
                placeholder="Search fresh produce, dairy, bakery..."
                className="h-10 w-full rounded-full border border-stone-300 bg-surface-canvas pl-4 pr-11 text-sm text-stone-900 placeholder:text-stone-500 transition-colors focus:border-brand-600 focus:bg-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              />
              <button
                type="submit"
                aria-label="Search catalogue"
                className="absolute right-1.5 top-1/2 flex h-7 w-7 -translate-y-1/2 items-center justify-center rounded-full bg-brand-600 text-white transition-colors hover:bg-brand-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-1"
              >
                <svg
                  aria-hidden="true"
                  viewBox="0 0 20 20"
                  fill="none"
                  className="h-4 w-4"
                >
                  <circle
                    cx="9"
                    cy="9"
                    r="5.5"
                    stroke="currentColor"
                    strokeWidth="2"
                  />
                  <path
                    d="m13.2 13.2 3.3 3.3"
                    stroke="currentColor"
                    strokeWidth="2"
                    strokeLinecap="round"
                  />
                </svg>
              </button>
            </div>
          </form>
        ) : null}

        <nav
          aria-label={isAdmin ? "Admin navigation" : "Storefront navigation"}
          className="flex flex-wrap items-center gap-2 sm:gap-3"
        >
          {isAdmin ? (
            <>
              <Link
                href="/admin"
                className="rounded-lg px-3 py-2 text-sm font-medium text-stone-700 hover:bg-stone-100 hover:text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              >
                Dashboard
              </Link>
              <Link
                href="/admin/inventory"
                className="rounded-lg px-3 py-2 text-sm font-medium text-stone-700 hover:bg-stone-100 hover:text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              >
                Inventory
              </Link>
              <Link
                href="/admin/login"
                className="rounded-lg px-3 py-2 text-sm font-medium text-stone-700 hover:bg-stone-100 hover:text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              >
                Staff Sign In
              </Link>
              <Link
                href="/"
                className="rounded-lg border border-stone-300 bg-white px-3.5 py-2 text-sm font-semibold text-stone-900 hover:bg-stone-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              >
                View Storefront
              </Link>
            </>
          ) : (
            <>
              <Link
                href="/catalogue"
                className="rounded-lg px-3 py-2 text-sm font-semibold text-brand-700 hover:bg-brand-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              >
                Browse Catalogue
              </Link>
              <CartHeaderBadge />
              <Link
                href="/admin/login"
                className="rounded-lg border border-stone-300 bg-white px-3 py-2 text-xs font-semibold text-stone-800 hover:bg-stone-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              >
                Staff Portal
              </Link>
            </>
          )}
        </nav>
      </div>
    </header>
  );
}
