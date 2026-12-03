import { cookies } from "next/headers";
import { handleAuthRefreshPost } from "@/lib/auth/bff-handlers";
import { getSessionCookieName } from "@/lib/auth/session";

export async function POST(request: Request): Promise<Response> {
  const cookieStore = await cookies();
  const cookieValue = cookieStore.get(getSessionCookieName())?.value;
  return handleAuthRefreshPost(request, cookieValue);
}
