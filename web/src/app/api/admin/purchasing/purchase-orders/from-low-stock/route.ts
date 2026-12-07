import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import { handlePurchaseOrderDraftFromLowStockPost } from "@/lib/purchasing/bff-handlers";

export async function POST(request: Request): Promise<Response> {
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handlePurchaseOrderDraftFromLowStockPost(request, rawCookie);
}
