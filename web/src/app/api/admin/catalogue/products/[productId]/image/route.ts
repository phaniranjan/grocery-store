import { cookies } from "next/headers";
import {
  handleAdminProductImageDelete,
  handleAdminProductImagePost,
} from "@/lib/admin-catalogue/bff-handlers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";

export async function POST(
  request: Request,
  context: { params: Promise<{ productId: string }> },
): Promise<Response> {
  const { productId } = await context.params;
  const cookieStore = await cookies();
  return handleAdminProductImagePost(
    request,
    productId,
    cookieStore.get(getSessionCookieName())?.value,
  );
}

export async function DELETE(
  request: Request,
  context: { params: Promise<{ productId: string }> },
): Promise<Response> {
  const { productId } = await context.params;
  const cookieStore = await cookies();
  return handleAdminProductImageDelete(
    request,
    productId,
    cookieStore.get(getSessionCookieName())?.value,
  );
}
