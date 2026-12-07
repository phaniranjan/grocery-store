import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import { handleAdminReturnRejectPost } from "@/lib/returns-refunds/bff-handlers";

export async function POST(
  request: Request,
  context: { params: Promise<{ returnId: string }> },
): Promise<Response> {
  const { returnId } = await context.params;
  const cookieStore = await cookies();
  return handleAdminReturnRejectPost(
    request,
    returnId,
    cookieStore.get(getSessionCookieName())?.value,
  );
}
