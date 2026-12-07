import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import { handleInventoryExportGet } from "@/lib/inventory/bff-handlers";

export async function GET(request: Request): Promise<Response> {
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handleInventoryExportGet(request, rawCookie);
}
