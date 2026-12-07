import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import { handleAdminReturnAuthorizePost } from "@/lib/returns-refunds/bff-handlers";

export async function POST(
  request: Request,
  context: { params: Promise<{ returnId: string }> },
): Promise<Response> {
  const { returnId } = await context.params;
  const cookieStore = await cookies();
  return handleAdminReturnAuthorizePost(
    request,
    returnId,
    cookieStore.get(getSessionCookieName())?.value,
  );
}
