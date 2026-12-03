import type { Metadata } from "next";
import { renderAdminSessionGate } from "@/components/admin/admin-session-gate";
import { AdminInventoryWorkspace } from "@/components/admin/inventory/admin-inventory-workspace";
import { getAdminSessionUser } from "@/lib/auth/server-session";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Inventory & Stock-Take",
};

export default async function AdminInventoryPage() {
  const session = await getAdminSessionUser();

  if (session.status !== "authenticated") {
    return renderAdminSessionGate(session);
  }

  return <AdminInventoryWorkspace user={session.user} />;
}
