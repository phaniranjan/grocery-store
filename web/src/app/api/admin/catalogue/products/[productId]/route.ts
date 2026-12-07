import { cookies } from "next/headers";
import { handleAdminProductUpdatePatch } from "@/lib/admin-catalogue/bff-handlers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";

export async function PATCH(
  request: Request,
  context: { params: Promise<{ productId: string }> },
): Promise<Response> {
  const { productId } = await context.params;
  const cookieStore = await cookies();
  return handleAdminProductUpdatePatch(
    request,
    productId,
    cookieStore.get(getSessionCookieName())?.value,
  );
}
