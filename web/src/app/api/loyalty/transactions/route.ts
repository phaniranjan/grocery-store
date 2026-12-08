import { cookies } from "next/headers";
import { getCustomerSessionCookieName } from "@/lib/auth/cookie-config";
import { handleCustomerLoyaltyTransactionsGet } from "@/lib/loyalty/bff-handlers";

export async function GET(request: Request): Promise<Response> {
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getCustomerSessionCookieName())?.value;
  return handleCustomerLoyaltyTransactionsGet(request, rawCookie);
}
