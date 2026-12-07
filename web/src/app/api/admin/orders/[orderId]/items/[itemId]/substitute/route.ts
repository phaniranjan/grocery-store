import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import { handleAdminOrderItemSubstitutePost } from "@/lib/ops/bff-handlers";

export async function POST(
  request: Request,
  context: { params: Promise<{ orderId: string; itemId: string }> },
): Promise<Response> {
  const { orderId, itemId } = await context.params;
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handleAdminOrderItemSubstitutePost(request, orderId, itemId, rawCookie);
}
