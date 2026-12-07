import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import { handlePurchaseOrderCloseShortPost } from "@/lib/purchasing/bff-handlers";

export async function POST(
  request: Request,
  context: { params: Promise<{ poId: string }> },
): Promise<Response> {
  const { poId } = await context.params;
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handlePurchaseOrderCloseShortPost(request, poId, rawCookie);
}
