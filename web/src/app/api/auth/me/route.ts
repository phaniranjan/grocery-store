import { cookies } from "next/headers";
import { handleAuthMeGet } from "@/lib/auth/bff-handlers";
import { getSessionCookieName } from "@/lib/auth/session";

export async function GET(): Promise<Response> {
  const cookieStore = await cookies();
  const cookieValue = cookieStore.get(getSessionCookieName())?.value;
  return handleAuthMeGet(cookieValue);
}
