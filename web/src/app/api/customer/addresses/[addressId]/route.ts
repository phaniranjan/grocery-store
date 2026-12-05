import { cookies } from "next/headers";
import { getCustomerSessionCookieName } from "@/lib/auth/cookie-config";
import {
  handleCustomerAddressDelete,
  handleCustomerAddressPatch,
} from "@/lib/customers/bff-handlers";

export async function PATCH(
  request: Request,
  context: { params: Promise<{ addressId: string }> },
): Promise<Response> {
  const { addressId } = await context.params;
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getCustomerSessionCookieName())?.value;
  return handleCustomerAddressPatch(request, addressId, rawCookie);
}

export async function DELETE(
  request: Request,
  context: { params: Promise<{ addressId: string }> },
): Promise<Response> {
  const { addressId } = await context.params;
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getCustomerSessionCookieName())?.value;
  return handleCustomerAddressDelete(request, addressId, rawCookie);
}
