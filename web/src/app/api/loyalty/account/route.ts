import { cookies } from "next/headers";
import { getCustomerSessionCookieName } from "@/lib/auth/cookie-config";
import { handleCustomerLoyaltyAccountGet } from "@/lib/loyalty/bff-handlers";

export async function GET(): Promise<Response> {
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getCustomerSessionCookieName())?.value;
  return handleCustomerLoyaltyAccountGet(rawCookie);
}
