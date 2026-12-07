import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import { handleAdminPromotionRedemptionsGet } from "@/lib/promotions/bff-handlers";

export async function GET(
  request: Request,
  context: { params: Promise<{ promotionId: string }> },
): Promise<Response> {
  const { promotionId } = await context.params;
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handleAdminPromotionRedemptionsGet(request, rawCookie, promotionId);
}
