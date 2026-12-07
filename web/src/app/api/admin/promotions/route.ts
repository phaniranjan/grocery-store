import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import {
  handleAdminPromotionsGet,
  handleAdminPromotionsPost,
} from "@/lib/promotions/bff-handlers";

export async function GET(request: Request): Promise<Response> {
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handleAdminPromotionsGet(request, rawCookie);
}

export async function POST(request: Request): Promise<Response> {
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handleAdminPromotionsPost(request, rawCookie);
}
