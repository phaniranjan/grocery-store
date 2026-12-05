import { handleSlotsGet } from "@/lib/slots/bff-handlers";

export async function GET(request: Request): Promise<Response> {
  return handleSlotsGet(request);
}
