import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import { handleInventoryMovementsGet } from "@/lib/inventory/bff-handlers";

export async function GET(
  request: Request,
  context: { params: Promise<{ productId: string }> },
): Promise<Response> {
  const { productId } = await context.params;
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handleInventoryMovementsGet(request, productId, rawCookie);
}
