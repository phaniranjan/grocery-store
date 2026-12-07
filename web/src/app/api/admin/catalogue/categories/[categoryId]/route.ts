import { cookies } from "next/headers";
import {
  handleAdminCategoryDelete,
  handleAdminCategoryUpdatePatch,
} from "@/lib/admin-catalogue/bff-handlers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";

export async function PATCH(
  request: Request,
  context: { params: Promise<{ categoryId: string }> },
): Promise<Response> {
  const { categoryId } = await context.params;
  const cookieStore = await cookies();
  return handleAdminCategoryUpdatePatch(
    request,
    categoryId,
    cookieStore.get(getSessionCookieName())?.value,
  );
}

export async function DELETE(
  request: Request,
  context: { params: Promise<{ categoryId: string }> },
): Promise<Response> {
  const { categoryId } = await context.params;
  const cookieStore = await cookies();
  return handleAdminCategoryDelete(
    request,
    categoryId,
    cookieStore.get(getSessionCookieName())?.value,
  );
}
