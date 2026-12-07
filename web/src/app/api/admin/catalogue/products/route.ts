import { cookies } from "next/headers";
import {
  handleAdminProductCreatePost,
  handleAdminProductsGet,
} from "@/lib/admin-catalogue/bff-handlers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";

export async function GET(request: Request): Promise<Response> {
  const cookieStore = await cookies();
  return handleAdminProductsGet(request, cookieStore.get(getSessionCookieName())?.value);
}

export async function POST(request: Request): Promise<Response> {
  const cookieStore = await cookies();
  return handleAdminProductCreatePost(request, cookieStore.get(getSessionCookieName())?.value);
}
