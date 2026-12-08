import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import { handleAdminNotificationDetailGet } from "@/lib/notifications/bff-handlers";

export async function GET(
  _request: Request,
  context: { params: Promise<{ notificationId: string }> },
): Promise<Response> {
  const { notificationId } = await context.params;
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handleAdminNotificationDetailGet(notificationId, rawCookie);
}
