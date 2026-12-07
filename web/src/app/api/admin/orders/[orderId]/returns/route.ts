import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import { handleAdminOrderReturnPost } from "@/lib/returns-refunds/bff-handlers";

export async function POST(
  request: Request,
  context: { params: Promise<{ orderId: string }> },
): Promise<Response> {
  const { orderId } = await context.params;
  const cookieStore = await cookies();
  return handleAdminOrderReturnPost(
    request,
    orderId,
    cookieStore.get(getSessionCookieName())?.value,
  );
}
