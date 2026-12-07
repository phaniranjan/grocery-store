import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import { handleSupplierProductUpsertPut } from "@/lib/purchasing/bff-handlers";

export async function PUT(
  request: Request,
  context: { params: Promise<{ supplierId: string }> },
): Promise<Response> {
  const { supplierId } = await context.params;
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handleSupplierProductUpsertPut(request, supplierId, rawCookie);
}
