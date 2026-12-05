import type { Metadata } from "next";
import { Suspense } from "react";
import { CheckoutWorkspace } from "@/components/storefront/checkout-workspace";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Checkout",
};

export default function CheckoutPage() {
  return (
    <Suspense fallback={<div className="mx-auto max-w-5xl px-4 py-10 text-sm">Loading checkout...</div>}>
      <CheckoutWorkspace />
    </Suspense>
  );
}
