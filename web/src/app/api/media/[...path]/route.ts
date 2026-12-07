import { handlePublicMediaGet } from "@/lib/admin-catalogue/bff-handlers";

export async function GET(
  _request: Request,
  context: { params: Promise<{ path: string[] }> },
): Promise<Response> {
  const { path } = await context.params;
  return handlePublicMediaGet(path);
}
