import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import { handleAdminLoyaltyCustomerDetailGet } from "@/lib/loyalty/bff-handlers";

export async function GET(
  request: Request,
  context: { params: Promise<{ customerId: string }> },
): Promise<Response> {
  const { customerId } = await context.params;
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handleAdminLoyaltyCustomerDetailGet(request, rawCookie, customerId);
}
