import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import { handleAdminReturnInspectPost } from "@/lib/returns-refunds/bff-handlers";

export async function POST(
  request: Request,
  context: { params: Promise<{ returnId: string }> },
): Promise<Response> {
  const { returnId } = await context.params;
  const cookieStore = await cookies();
  return handleAdminReturnInspectPost(
    request,
    returnId,
    cookieStore.get(getSessionCookieName())?.value,
  );
}
