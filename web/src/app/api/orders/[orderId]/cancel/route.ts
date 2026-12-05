import { cookies } from "next/headers";
import { getCustomerSessionCookieName } from "@/lib/auth/cookie-config";
import { handleOrderCancelPost } from "@/lib/orders/bff-handlers";

export async function POST(
  request: Request,
  context: { params: Promise<{ orderId: string }> },
): Promise<Response> {
  const { orderId } = await context.params;
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getCustomerSessionCookieName())?.value;
  return handleOrderCancelPost(request, orderId, rawCookie);
}
