import { handlePublicCategoriesGet } from "@/lib/catalogue/api";

export async function GET(): Promise<Response> {
  return handlePublicCategoriesGet();
}
