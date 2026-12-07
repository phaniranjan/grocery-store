import { cookies } from "next/headers";
import {
  handleAdminTaxCategoriesGet,
  handleAdminTaxCategoryCreatePost,
} from "@/lib/admin-catalogue/bff-handlers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";

export async function GET(request: Request): Promise<Response> {
  const cookieStore = await cookies();
  return handleAdminTaxCategoriesGet(request, cookieStore.get(getSessionCookieName())?.value);
}

export async function POST(request: Request): Promise<Response> {
  const cookieStore = await cookies();
  return handleAdminTaxCategoryCreatePost(request, cookieStore.get(getSessionCookieName())?.value);
}
