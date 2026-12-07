import { cookies } from "next/headers";
import { getCustomerSessionCookieName } from "@/lib/auth/cookie-config";
import { handleCustomerReturnCancelPost } from "@/lib/returns-refunds/bff-handlers";

export async function POST(
  request: Request,
  context: { params: Promise<{ returnId: string }> },
): Promise<Response> {
  const { returnId } = await context.params;
  const cookieStore = await cookies();
  return handleCustomerReturnCancelPost(
    request,
    returnId,
    cookieStore.get(getCustomerSessionCookieName())?.value,
  );
}
