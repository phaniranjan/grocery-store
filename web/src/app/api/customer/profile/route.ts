import { cookies } from "next/headers";
import { getCustomerSessionCookieName } from "@/lib/auth/cookie-config";
import {
  handleCustomerProfileGet,
  handleCustomerProfilePatch,
} from "@/lib/customers/bff-handlers";

export async function GET(): Promise<Response> {
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getCustomerSessionCookieName())?.value;
  return handleCustomerProfileGet(rawCookie);
}

export async function PATCH(request: Request): Promise<Response> {
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getCustomerSessionCookieName())?.value;
  return handleCustomerProfilePatch(request, rawCookie);
}
