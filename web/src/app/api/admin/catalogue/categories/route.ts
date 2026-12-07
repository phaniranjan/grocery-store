import { cookies } from "next/headers";
import {
  handleAdminCategoriesGet,
  handleAdminCategoryCreatePost,
} from "@/lib/admin-catalogue/bff-handlers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";

export async function GET(): Promise<Response> {
  const cookieStore = await cookies();
  return handleAdminCategoriesGet(cookieStore.get(getSessionCookieName())?.value);
}

export async function POST(request: Request): Promise<Response> {
  const cookieStore = await cookies();
  return handleAdminCategoryCreatePost(request, cookieStore.get(getSessionCookieName())?.value);
}
