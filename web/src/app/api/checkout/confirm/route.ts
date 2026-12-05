import { cookies } from "next/headers";
import { getCustomerSessionCookieName } from "@/lib/auth/cookie-config";
import { handleCheckoutConfirmPost } from "@/lib/checkout/bff-handlers";

export async function POST(request: Request): Promise<Response> {
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getCustomerSessionCookieName())?.value;
  return handleCheckoutConfirmPost(request, rawCookie);
}
