import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import { handleSupplierProductDelete } from "@/lib/purchasing/bff-handlers";

export async function DELETE(
  request: Request,
  context: { params: Promise<{ supplierId: string; productId: string }> },
): Promise<Response> {
  const { supplierId, productId } = await context.params;
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handleSupplierProductDelete(request, supplierId, productId, rawCookie);
}
