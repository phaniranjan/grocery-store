import type { ReactNode } from "react";
import { SiteFooter } from "@/components/layout/site-footer";
import { SiteHeader } from "@/components/layout/site-header";
import { StorefrontCartProvider } from "@/components/storefront/cart-provider";

export default function StorefrontLayout({ children }: { children: ReactNode }) {
  return (
    <StorefrontCartProvider>
      <div className="flex min-h-screen flex-col bg-surface-canvas">
        <SiteHeader variant="storefront" />
        <main id="main-content" className="flex-1">
          {children}
        </main>
        <SiteFooter />
      </div>
    </StorefrontCartProvider>
  );
}
