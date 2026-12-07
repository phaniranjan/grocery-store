import { cookies } from "next/headers";
import { getCustomerSessionCookieName } from "@/lib/auth/cookie-config";
import { handleCustomerRefundRequestCancelPost } from "@/lib/returns-refunds/bff-handlers";

export async function POST(
  request: Request,
  context: { params: Promise<{ requestId: string }> },
): Promise<Response> {
  const { requestId } = await context.params;
  const cookieStore = await cookies();
  return handleCustomerRefundRequestCancelPost(
    request,
    requestId,
    cookieStore.get(getCustomerSessionCookieName())?.value,
  );
}
