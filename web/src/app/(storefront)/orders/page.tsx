import type { Metadata } from "next";
import { OrdersListWorkspace } from "@/components/storefront/orders-list-workspace";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Your Orders",
};

export default function OrdersPage() {
  return <OrdersListWorkspace />;
}
