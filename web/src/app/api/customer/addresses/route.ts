import { cookies } from "next/headers";
import { getCustomerSessionCookieName } from "@/lib/auth/cookie-config";
import {
  handleCustomerAddressCreatePost,
  handleCustomerAddressesGet,
} from "@/lib/customers/bff-handlers";

export async function GET(): Promise<Response> {
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getCustomerSessionCookieName())?.value;
  return handleCustomerAddressesGet(rawCookie);
}

export async function POST(request: Request): Promise<Response> {
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getCustomerSessionCookieName())?.value;
  return handleCustomerAddressCreatePost(request, rawCookie);
}
