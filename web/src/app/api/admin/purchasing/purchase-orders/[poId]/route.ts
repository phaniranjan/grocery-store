import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import {
  handlePurchaseOrderDetailGet,
  handlePurchaseOrderUpdatePatch,
} from "@/lib/purchasing/bff-handlers";

export async function GET(
  _request: Request,
  context: { params: Promise<{ poId: string }> },
): Promise<Response> {
  const { poId } = await context.params;
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handlePurchaseOrderDetailGet(poId, rawCookie);
}

export async function PATCH(
  request: Request,
  context: { params: Promise<{ poId: string }> },
): Promise<Response> {
  const { poId } = await context.params;
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handlePurchaseOrderUpdatePatch(request, poId, rawCookie);
}
