import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import {
  handleAdminPromotionDetailGet,
  handleAdminPromotionPatch,
} from "@/lib/promotions/bff-handlers";

export async function GET(
  request: Request,
  context: { params: Promise<{ promotionId: string }> },
): Promise<Response> {
  const { promotionId } = await context.params;
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handleAdminPromotionDetailGet(request, rawCookie, promotionId);
}

export async function PATCH(
  request: Request,
  context: { params: Promise<{ promotionId: string }> },
): Promise<Response> {
  const { promotionId } = await context.params;
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handleAdminPromotionPatch(request, rawCookie, promotionId);
}
