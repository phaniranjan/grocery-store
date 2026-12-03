import { handleAdminLoginPost } from "@/lib/auth/bff-handlers";

export async function POST(request: Request): Promise<Response> {
  return handleAdminLoginPost(request);
}
