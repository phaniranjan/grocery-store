import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import { handleAdminRefundRequestsGet } from "@/lib/returns-refunds/bff-handlers";

export async function GET(request: Request): Promise<Response> {
  const cookieStore = await cookies();
  return handleAdminRefundRequestsGet(request, cookieStore.get(getSessionCookieName())?.value);
}
