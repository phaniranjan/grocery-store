import { cookies } from "next/headers";
import { getCustomerSessionCookieName } from "@/lib/auth/cookie-config";
import {
  handleCartItemRemoveDelete,
  handleCartItemUpdatePatch,
} from "@/lib/cart/bff-handlers";

export async function PATCH(
  request: Request,
  context: { params: Promise<{ productId: string }> },
): Promise<Response> {
  const { productId } = await context.params;
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getCustomerSessionCookieName())?.value;
  return handleCartItemUpdatePatch(request, productId, rawCookie);
}

export async function DELETE(
  request: Request,
  context: { params: Promise<{ productId: string }> },
): Promise<Response> {
  const { productId } = await context.params;
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getCustomerSessionCookieName())?.value;
  return handleCartItemRemoveDelete(request, productId, rawCookie);
}
