import { cookies } from "next/headers";
import { handleAdminEnrichmentRetryPost } from "@/lib/admin-catalogue/bff-handlers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";

export async function POST(
  request: Request,
  context: { params: Promise<{ enrichmentId: string }> },
): Promise<Response> {
  const { enrichmentId } = await context.params;
  const cookieStore = await cookies();
  return handleAdminEnrichmentRetryPost(
    request,
    enrichmentId,
    cookieStore.get(getSessionCookieName())?.value,
  );
}
