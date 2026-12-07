import { cookies } from "next/headers";
import { getSessionCookieName } from "@/lib/auth/cookie-config";
import {
  handleAdminSlotCreatePost,
  handleAdminSlotsListGet,
} from "@/lib/ops/bff-handlers";

export async function GET(request: Request): Promise<Response> {
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handleAdminSlotsListGet(request, rawCookie);
}

export async function POST(request: Request): Promise<Response> {
  const cookieStore = await cookies();
  const rawCookie = cookieStore.get(getSessionCookieName())?.value;
  return handleAdminSlotCreatePost(request, rawCookie);
}
