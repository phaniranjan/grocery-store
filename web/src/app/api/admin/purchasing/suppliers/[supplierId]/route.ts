import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import {
  handleSupplierDetailGet,
  handleSupplierUpdatePatch,
} from "@/lib/purchasing/bff-handlers";

export async function GET(
  _request: Request,
  context: { params: Promise<{ supplierId: string }> },
): Promise<Response> {
  const { supplierId } = await context.params;
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handleSupplierDetailGet(supplierId, rawCookie);
}

export async function PATCH(
  request: Request,
  context: { params: Promise<{ supplierId: string }> },
): Promise<Response> {
  const { supplierId } = await context.params;
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handleSupplierUpdatePatch(request, supplierId, rawCookie);
}
