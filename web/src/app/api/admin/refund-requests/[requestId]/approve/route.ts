import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import { handleAdminRefundRequestApprovePost } from "@/lib/returns-refunds/bff-handlers";

export async function POST(
  request: Request,
  context: { params: Promise<{ requestId: string }> },
): Promise<Response> {
  const { requestId } = await context.params;
  const cookieStore = await cookies();
  return handleAdminRefundRequestApprovePost(
    request,
    requestId,
    cookieStore.get(getSessionCookieName())?.value,
  );
}
