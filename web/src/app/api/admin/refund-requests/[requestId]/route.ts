import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import { handleAdminRefundRequestDetailGet } from "@/lib/returns-refunds/bff-handlers";

export async function GET(
  _request: Request,
  context: { params: Promise<{ requestId: string }> },
): Promise<Response> {
  const { requestId } = await context.params;
  const cookieStore = await cookies();
  return handleAdminRefundRequestDetailGet(
    requestId,
    cookieStore.get(getSessionCookieName())?.value,
  );
}
