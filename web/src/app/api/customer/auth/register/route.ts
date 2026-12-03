import { handleCustomerRegisterPost } from "@/lib/customer-auth/bff-handlers";

export async function POST(request: Request): Promise<Response> {
  return handleCustomerRegisterPost(request);
}
