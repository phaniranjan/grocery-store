import type { Metadata } from "next";
import { headers } from "next/headers";
import type { ReactNode } from "react";
import "./globals.css";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: {
    default: "Grocery Store — Fresh Groceries Delivered",
    template: "%s | Grocery Store",
  },
  description:
    "Browse everyday essentials and choose home delivery or store collection.",
};

export default async function RootLayout({ children }: { children: ReactNode }) {
  // Reading x-nonce forces per-request SSR so Next.js tags runtime scripts with the request nonce.
  const requestHeaders = await headers();
  const nonce = requestHeaders.get("x-nonce") ?? undefined;

  return (
    <html lang="en-IE" data-csp-nonce={nonce ? "active" : undefined}>
      <body className="min-h-screen antialiased">{children}</body>
    </html>
  );
}
