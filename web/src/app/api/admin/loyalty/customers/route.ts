import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import { handleAdminLoyaltyCustomersGet } from "@/lib/loyalty/bff-handlers";

export async function GET(request: Request): Promise<Response> {
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handleAdminLoyaltyCustomersGet(request, rawCookie);
}
