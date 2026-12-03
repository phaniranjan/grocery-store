import { handlePublicProductsGet } from "@/lib/catalogue/api";

export async function GET(request: Request): Promise<Response> {
  return handlePublicProductsGet(request);
}
