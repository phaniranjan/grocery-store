import { handlePublicProductDetailGet } from "@/lib/catalogue/api";

export async function GET(
  _request: Request,
  context: { params: Promise<{ productId: string }> },
): Promise<Response> {
  const { productId } = await context.params;
  return handlePublicProductDetailGet(productId);
}
