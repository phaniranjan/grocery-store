import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import { handleAdminLoyaltyAdjustmentPost } from "@/lib/loyalty/bff-handlers";

export async function POST(
  request: Request,
  context: { params: Promise<{ customerId: string }> },
): Promise<Response> {
  const { customerId } = await context.params;
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handleAdminLoyaltyAdjustmentPost(request, rawCookie, customerId);
}
