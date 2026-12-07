import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import { handleAdminRefundsLedgerGet } from "@/lib/returns-refunds/bff-handlers";

export async function GET(request: Request): Promise<Response> {
  const cookieStore = await cookies();
  return handleAdminRefundsLedgerGet(request, cookieStore.get(getSessionCookieName())?.value);
}
