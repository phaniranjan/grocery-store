import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import { handleAdminReturnDetailGet } from "@/lib/returns-refunds/bff-handlers";

export async function GET(
  _request: Request,
  context: { params: Promise<{ returnId: string }> },
): Promise<Response> {
  const { returnId } = await context.params;
  const cookieStore = await cookies();
  return handleAdminReturnDetailGet(returnId, cookieStore.get(getSessionCookieName())?.value);
}
