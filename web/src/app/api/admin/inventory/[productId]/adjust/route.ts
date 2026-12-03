import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import { handleInventoryAdjustPost } from "@/lib/inventory/bff-handlers";

export async function POST(
  request: Request,
  context: { params: Promise<{ productId: string }> },
): Promise<Response> {
  const { productId } = await context.params;
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handleInventoryAdjustPost(request, productId, rawCookie);
}
