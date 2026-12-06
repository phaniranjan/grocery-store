import { handleHealthGet } from "@/lib/health";

export const dynamic = "force-dynamic";

export async function GET(request: Request): Promise<Response> {
  return handleHealthGet(request);
}
