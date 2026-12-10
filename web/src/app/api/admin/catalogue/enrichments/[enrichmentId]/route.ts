import { cookies } from "next/headers";
import { handleAdminEnrichmentDetailGet } from "@/lib/admin-catalogue/bff-handlers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";

export async function GET(
  _request: Request,
  context: { params: Promise<{ enrichmentId: string }> },
): Promise<Response> {
  const { enrichmentId } = await context.params;
  const cookieStore = await cookies();
  return handleAdminEnrichmentDetailGet(
    enrichmentId,
    cookieStore.get(getSessionCookieName())?.value,
  );
}
