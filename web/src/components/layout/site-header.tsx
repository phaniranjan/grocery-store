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

      <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-4 px-4 py-3.5 sm:px-6 lg:px-8">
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

        <nav
          aria-label={isAdmin ? "Admin navigation" : "Storefront navigation"}
          className="flex flex-wrap items-center gap-2 sm:gap-4"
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
              <span className="hidden text-xs font-medium text-stone-600 sm:inline">
                Home Delivery &amp; Store Collection
              </span>
              <Link
                href="/catalogue"
                className="rounded-lg px-3 py-2 text-sm font-semibold text-brand-700 hover:bg-brand-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              >
                Browse Catalogue
              </Link>
              <CartHeaderBadge />
              <Link
                href="/admin/login"
                className="rounded-lg border border-stone-300 bg-white px-3.5 py-2 text-sm font-semibold text-stone-900 hover:bg-stone-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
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
