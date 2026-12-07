import { cookies } from "next/headers";
import { handleAdminTaxCategoryUpdatePatch } from "@/lib/admin-catalogue/bff-handlers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";

export async function PATCH(
  request: Request,
  context: { params: Promise<{ taxCategoryId: string }> },
): Promise<Response> {
  const { taxCategoryId } = await context.params;
  const cookieStore = await cookies();
  return handleAdminTaxCategoryUpdatePatch(
    request,
    taxCategoryId,
    cookieStore.get(getSessionCookieName())?.value,
  );
}
