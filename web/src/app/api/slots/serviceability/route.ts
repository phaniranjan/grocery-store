import { handleSlotServiceabilityGet } from "@/lib/slots/bff-handlers";

export async function GET(request: Request): Promise<Response> {
  return handleSlotServiceabilityGet(request);
}
