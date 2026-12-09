import { cookies } from "next/headers";
import { handleAdminEnrichmentRejectPost } from "@/lib/admin-catalogue/bff-handlers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";

export async function POST(
  request: Request,
  context: { params: Promise<{ enrichmentId: string }> },
): Promise<Response> {
  const { enrichmentId } = await context.params;
  const cookieStore = await cookies();
  return handleAdminEnrichmentRejectPost(
    request,
    enrichmentId,
    cookieStore.get(getSessionCookieName())?.value,
  );
}
