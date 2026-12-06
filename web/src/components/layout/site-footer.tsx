import Link from "next/link";

export function SiteFooter() {
  return (
    <footer className="border-t border-stone-200 bg-white">
      <div className="mx-auto grid max-w-7xl gap-8 px-4 py-10 text-sm text-stone-600 sm:grid-cols-2 sm:px-6 lg:grid-cols-3 lg:px-8">
        <div className="space-y-2">
          <p className="font-semibold text-stone-900">
            Grocery Store — Ireland (EUR)
          </p>
          <p className="text-xs leading-relaxed text-stone-600">
            Single-store fulfilment supporting Home Delivery &amp; Store Collection.
          </p>
          <p className="text-xs leading-relaxed text-stone-500">
            EUR prices display itemised Irish VAT and applicable Re-turn DRS deposits per product.
          </p>
        </div>

        <div className="space-y-2">
          <h2 className="text-xs font-bold uppercase tracking-wider text-stone-700">
            Shop
          </h2>
          <ul className="space-y-1.5 text-xs">
            <li>
              <Link
                href="/"
                className="font-medium text-stone-700 hover:text-brand-700 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              >
                Home
              </Link>
            </li>
            <li>
              <Link
                href="/catalogue"
                className="font-medium text-stone-700 hover:text-brand-700 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              >
                Browse Catalogue
              </Link>
            </li>
            <li>
              <Link
                href="/cart"
                className="font-medium text-stone-700 hover:text-brand-700 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              >
                Shopping Cart
              </Link>
            </li>
          </ul>
        </div>

        <div className="space-y-2">
          <h2 className="text-xs font-bold uppercase tracking-wider text-stone-700">
            Account &amp; Store
          </h2>
          <ul className="space-y-1.5 text-xs">
            <li>
              <Link
                href="/account"
                className="font-medium text-stone-700 hover:text-brand-700 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              >
                Customer Account
              </Link>
            </li>
            <li>
              <Link
                href="/orders"
                className="font-medium text-stone-700 hover:text-brand-700 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              >
                My Orders
              </Link>
            </li>
            <li>
              <Link
                href="/admin/login"
                className="font-medium text-stone-700 hover:text-brand-700 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              >
                Staff Portal
              </Link>
            </li>
          </ul>
        </div>
      </div>
    </footer>
  );
}
