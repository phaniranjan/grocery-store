import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import {
  handlePurchaseOrderCreatePost,
  handlePurchaseOrdersListGet,
} from "@/lib/purchasing/bff-handlers";

export async function GET(request: Request): Promise<Response> {
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handlePurchaseOrdersListGet(request, rawCookie);
}

export async function POST(request: Request): Promise<Response> {
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handlePurchaseOrderCreatePost(request, rawCookie);
}
