import { cookies } from "next/headers";
import { getCustomerSessionCookieName } from "@/lib/auth/cookie-config";
import {
  handleCustomerReturnPost,
  handleCustomerReturnsGet,
} from "@/lib/returns-refunds/bff-handlers";

export async function GET(
  _request: Request,
  context: { params: Promise<{ orderId: string }> },
): Promise<Response> {
  const { orderId } = await context.params;
  const cookieStore = await cookies();
  return handleCustomerReturnsGet(
    orderId,
    cookieStore.get(getCustomerSessionCookieName())?.value,
  );
}

export async function POST(
  request: Request,
  context: { params: Promise<{ orderId: string }> },
): Promise<Response> {
  const { orderId } = await context.params;
  const cookieStore = await cookies();
  return handleCustomerReturnPost(
    request,
    orderId,
    cookieStore.get(getCustomerSessionCookieName())?.value,
  );
}
