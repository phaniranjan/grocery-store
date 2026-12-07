import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import { handleAdminSlotUpdatePatch } from "@/lib/ops/bff-handlers";

export async function PATCH(
  request: Request,
  context: { params: Promise<{ slotId: string }> },
): Promise<Response> {
  const { slotId } = await context.params;
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handleAdminSlotUpdatePatch(request, slotId, rawCookie);
}
