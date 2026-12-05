"use client";

import Link from "next/link";
import { useOptionalStorefrontCart } from "@/components/storefront/cart-provider";

export function CartHeaderBadge() {
  const cartCtx = useOptionalStorefrontCart();
  const itemCount = cartCtx?.itemCount ?? 0;
  const isAuthenticated = cartCtx?.authStatus === "authenticated";
  const firstName = cartCtx?.customer?.profile?.first_name;

  return (
    <div className="flex items-center gap-2">
      <Link
        href="/cart"
        className="inline-flex items-center gap-1.5 rounded-lg bg-brand-600 px-3 py-2 text-sm font-semibold text-white shadow-sm hover:bg-brand-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2"
      >
        <span>Cart</span>
        <span
          aria-label={`${itemCount} items in cart`}
          className="rounded-full bg-white/20 px-1.5 py-0.5 text-xs font-bold leading-none"
        >
          {itemCount}
        </span>
      </Link>

      {isAuthenticated ? (
        <Link
          href="/orders"
          className="rounded-lg px-2.5 py-2 text-sm font-medium text-stone-700 hover:bg-stone-100 hover:text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
        >
          Orders
        </Link>
      ) : null}

      <Link
        href="/account"
        className="rounded-lg px-2.5 py-2 text-sm font-medium text-stone-700 hover:bg-stone-100 hover:text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
      >
        {isAuthenticated ? (firstName ? `Hi, ${firstName}` : "Account") : "Sign In"}
      </Link>
    </div>
  );
}
