import { getApiBaseUrl } from "@/lib/env";

export function SiteFooter() {
  const apiBaseUrl = getApiBaseUrl();

  return (
    <footer className="border-t border-stone-200 bg-white">
      <div className="mx-auto flex max-w-7xl flex-col gap-3 px-4 py-6 text-xs text-stone-600 sm:flex-row sm:items-center sm:justify-between sm:px-6 lg:px-8">
        <div className="space-y-1">
          <p className="font-semibold text-stone-800">
            Grocery Store — Ireland (EUR)
          </p>
          <p>
            Single-store fulfilment supporting Home Delivery &amp; Store Collection.
          </p>
        </div>

        <div className="flex flex-col gap-1 sm:text-right">
          <p>API Target: {apiBaseUrl}</p>
          <p>Foundation shell (Cycle 1.5.1) — live catalogue &amp; auth client next.</p>
        </div>
      </div>
    </footer>
  );
}
