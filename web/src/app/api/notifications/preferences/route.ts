import { cookies } from "next/headers";
import { getCustomerSessionCookieName } from "@/lib/auth/cookie-config";
import {
  handleCustomerNotificationPreferencesGet,
  handleCustomerNotificationPreferencesPatch,
} from "@/lib/notifications/bff-handlers";

export async function GET(): Promise<Response> {
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getCustomerSessionCookieName())?.value;
  return handleCustomerNotificationPreferencesGet(rawCookie);
}

export async function PATCH(request: Request): Promise<Response> {
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getCustomerSessionCookieName())?.value;
  return handleCustomerNotificationPreferencesPatch(request, rawCookie);
}
