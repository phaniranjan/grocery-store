import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { OrderDetailWorkspace } from "@/components/storefront/order-detail-workspace";
import { isValidUuid } from "@/lib/catalogue/query";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Order Details",
};

export default async function OrderDetailPage({
  params,
}: {
  params: Promise<{ orderId: string }>;
}) {
  const { orderId } = await params;

  if (!isValidUuid(orderId)) {
    notFound();
  }

  return <OrderDetailWorkspace orderId={orderId} />;
}
