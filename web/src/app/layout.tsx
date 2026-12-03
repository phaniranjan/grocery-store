import type { Metadata } from "next";
import type { ReactNode } from "react";
import "./globals.css";

export const metadata: Metadata = {
  title: {
    default: "Grocery Store — Fresh Groceries Delivered",
    template: "%s | Grocery Store",
  },
  description:
    "Browse everyday essentials and choose home delivery or store collection.",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en-IE">
      <body className="min-h-screen antialiased">{children}</body>
    </html>
  );
}
