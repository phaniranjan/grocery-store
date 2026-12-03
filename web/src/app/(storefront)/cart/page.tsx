import type { Metadata } from "next";
import { CartWorkspace } from "@/components/storefront/cart-workspace";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Shopping Cart",
};

export default function CartPage() {
  return <CartWorkspace />;
}
