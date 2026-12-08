import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import {
  handleAdminLoyaltyConfigGet,
  handleAdminLoyaltyConfigPatch,
} from "@/lib/loyalty/bff-handlers";

export async function GET(): Promise<Response> {
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handleAdminLoyaltyConfigGet(rawCookie);
}

export async function PATCH(request: Request): Promise<Response> {
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handleAdminLoyaltyConfigPatch(request, rawCookie);
}
