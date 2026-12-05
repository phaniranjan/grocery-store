import { cookies } from "next/headers";
import { getCustomerSessionCookieName } from "@/lib/auth/cookie-config";
import {
  handleCartPromoApplyPost,
  handleCartPromoRemoveDelete,
} from "@/lib/cart/bff-handlers";

export async function POST(request: Request): Promise<Response> {
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getCustomerSessionCookieName())?.value;
  return handleCartPromoApplyPost(request, rawCookie);
}

export async function DELETE(request: Request): Promise<Response> {
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getCustomerSessionCookieName())?.value;
  return handleCartPromoRemoveDelete(request, rawCookie);
}
