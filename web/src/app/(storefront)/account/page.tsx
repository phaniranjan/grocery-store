import type { Metadata } from "next";
import { Suspense } from "react";
import { CustomerAuthCard } from "@/components/storefront/customer-auth-card";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Customer Account",
};

export default function CustomerAccountPage() {
  return (
    <Suspense fallback={<div className="mx-auto max-w-lg px-4 py-10 text-sm">Loading...</div>}>
      <CustomerAuthCard />
    </Suspense>
  );
}
