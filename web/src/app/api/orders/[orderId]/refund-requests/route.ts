import { cookies } from "next/headers";
import { getCustomerSessionCookieName } from "@/lib/auth/cookie-config";
import {
  handleCustomerRefundRequestPost,
  handleCustomerRefundRequestsGet,
} from "@/lib/returns-refunds/bff-handlers";

export async function GET(
  _request: Request,
  context: { params: Promise<{ orderId: string }> },
): Promise<Response> {
  const { orderId } = await context.params;
  const cookieStore = await cookies();
  return handleCustomerRefundRequestsGet(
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
  return handleCustomerRefundRequestPost(
    request,
    orderId,
    cookieStore.get(getCustomerSessionCookieName())?.value,
  );
}
