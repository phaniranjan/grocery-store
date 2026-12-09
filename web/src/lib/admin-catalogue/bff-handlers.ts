import { unwrapApiResult, type ApiClient } from "@/lib/api/client";
import { ApiClientError, toApiClientError } from "@/lib/api/errors";
import { withAdminSession, type BffHandlerDeps } from "@/lib/auth/bff-handlers";
import { validateSameOriginRequest } from "@/lib/auth/csrf";
import { ADMIN_ONLY_ROLES, MANAGER_ROLES, type UserRole } from "@/lib/auth/roles";
import type { ProductSortOrder } from "@/lib/admin-catalogue/types";
import { getServerApiBaseUrl } from "@/lib/env";

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const SAFE_MEDIA_PATH_RE =
  /^products\/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\/[0-9a-f]{32}\.(jpg|png|webp)$/;
const MAX_IMAGE_UPLOAD_BYTES = 5 * 1024 * 1024;
const ALLOWED_UPLOAD_MIME_TYPES: ReadonlySet<string> = new Set([
  "",
  "application/octet-stream",
  "image/jpeg",
  "image/jpg",
  "image/pjpeg",
  "image/png",
  "image/webp",
]);

function jsonBffError(
  status: number,
  code: string,
  message: string,
  details?: unknown,
): Response {
  return Response.json(
    {
      error: {
        code,
        message,
        ...(details !== undefined ? { details } : {}),
      },
    },
    { status, headers: { "Cache-Control": "no-store" } },
  );
}

function mapApiClientError(error: ApiClientError, unavailableMsg: string): Response {
  const status = error.status === 0 ? 503 : error.status;
  return jsonBffError(
    status,
    error.code,
    error.status === 0 ? unavailableMsg : error.message,
    error.details ?? undefined,
  );
}

function parseNonNegativeInt(raw: string | null, fallback: number): number {
  if (!raw) {
    return fallback;
  }
  const parsed = Number.parseInt(raw, 10);
  if (!Number.isFinite(parsed) || parsed < 0) {
    return fallback;
  }
  return parsed;
}

async function runAuthorizedAction<T>(params: {
  cookieValue: string | undefined;
  deps: BffHandlerDeps;
  allowedRoles: ReadonlySet<UserRole>;
  unavailableMsg: string;
  successStatus?: number;
  fn: (ctx: { client: ApiClient; accessToken: string }) => Promise<T>;
}): Promise<Response> {
  return withAdminSession(
    params.cookieValue,
    { ...params.deps, allowedRoles: params.allowedRoles },
    async ({ client, accessToken }) => {
      try {
        const data = await params.fn({ client, accessToken });
        if (params.successStatus === 204) {
          return new Response(null, {
            status: 204,
            headers: { "Cache-Control": "no-store" },
          });
        }
        return Response.json(data, {
          status: params.successStatus ?? 200,
          headers: { "Cache-Control": "no-store" },
        });
      } catch (error) {
        if (error instanceof ApiClientError) {
          return mapApiClientError(error, params.unavailableMsg);
        }
        return jsonBffError(503, "CATALOGUE_SERVICE_UNAVAILABLE", params.unavailableMsg);
      }
    },
  );
}

async function runAuthorizedJsonMutation<TBody, TResult>(params: {
  request: Request;
  cookieValue: string | undefined;
  deps: BffHandlerDeps;
  allowedRoles: ReadonlySet<UserRole>;
  unavailableMsg: string;
  successStatus?: number;
  resourceId?: string;
  resourceErrorCode?: string;
  resourceErrorMessage?: string;
  fn: (ctx: { client: ApiClient; accessToken: string; body: TBody }) => Promise<TResult>;
}): Promise<Response> {
  if (!validateSameOriginRequest(params.request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }
  if (params.resourceId !== undefined && !UUID_PATTERN.test(params.resourceId)) {
    return jsonBffError(
      400,
      params.resourceErrorCode ?? "INVALID_ID",
      params.resourceErrorMessage ?? "Invalid identifier.",
    );
  }

  let body: TBody;
  try {
    body = (await params.request.json()) as TBody;
  } catch {
    return jsonBffError(400, "INVALID_REQUEST", "Invalid JSON payload.");
  }

  return runAuthorizedAction({
    cookieValue: params.cookieValue,
    deps: params.deps,
    allowedRoles: params.allowedRoles,
    unavailableMsg: params.unavailableMsg,
    successStatus: params.successStatus,
    fn: ({ client, accessToken }) => params.fn({ client, accessToken, body }),
  });
}

export async function handleAdminCategoriesGet(
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  return runAuthorizedAction({
    cookieValue,
    deps,
    allowedRoles: MANAGER_ROLES,
    unavailableMsg: "Unable to load store categories right now.",
    fn: ({ client, accessToken }) =>
      unwrapApiResult(
        client.GET("/api/v1/admin/categories", {
          headers: { Authorization: `Bearer ${accessToken}` },
        }),
      ),
  });
}

export async function handleAdminCategoryCreatePost(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  return runAuthorizedJsonMutation({
    request,
    cookieValue,
    deps,
    allowedRoles: MANAGER_ROLES,
    unavailableMsg: "Unable to create category right now.",
    successStatus: 201,
    fn: ({ client, accessToken, body }) =>
      unwrapApiResult(
        client.POST("/api/v1/admin/categories", {
          headers: { Authorization: `Bearer ${accessToken}` },
          body: body as never,
        }),
      ),
  });
}

export async function handleAdminCategoryUpdatePatch(
  request: Request,
  categoryId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  return runAuthorizedJsonMutation({
    request,
    cookieValue,
    deps,
    allowedRoles: MANAGER_ROLES,
    unavailableMsg: "Unable to update category right now.",
    resourceId: categoryId,
    resourceErrorCode: "INVALID_CATEGORY_ID",
    resourceErrorMessage: "Invalid category identifier.",
    fn: ({ client, accessToken, body }) =>
      unwrapApiResult(
        client.PATCH("/api/v1/admin/categories/{category_id}", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { path: { category_id: categoryId } },
          body: body as never,
        }),
      ),
  });
}

export async function handleAdminCategoryDelete(
  request: Request,
  categoryId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }
  if (!UUID_PATTERN.test(categoryId)) {
    return jsonBffError(400, "INVALID_CATEGORY_ID", "Invalid category identifier.");
  }

  return runAuthorizedAction({
    cookieValue,
    deps,
    allowedRoles: MANAGER_ROLES,
    unavailableMsg: "Unable to delete category right now.",
    successStatus: 204,
    fn: async ({ client, accessToken }) => {
      const result = await client.DELETE("/api/v1/admin/categories/{category_id}", {
        headers: { Authorization: `Bearer ${accessToken}` },
        params: { path: { category_id: categoryId } },
      });
      if (result.error !== undefined || !result.response.ok) {
        throw toApiClientError({
          status: result.response.status,
          errorBody: result.error,
          responseHeaders: result.response.headers,
        });
      }
      return null;
    },
  });
}

export async function handleAdminProductsGet(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const q = url.searchParams.get("q")?.trim() || null;
  const rawCategoryId = url.searchParams.get("category_id")?.trim() || null;
  if (rawCategoryId && !UUID_PATTERN.test(rawCategoryId)) {
    return jsonBffError(400, "INVALID_CATEGORY_ID", "Invalid category filter.");
  }
  const rawTaxCategoryId = url.searchParams.get("tax_category_id")?.trim() || null;
  if (rawTaxCategoryId && !UUID_PATTERN.test(rawTaxCategoryId)) {
    return jsonBffError(400, "INVALID_TAX_CATEGORY_ID", "Invalid VAT category filter.");
  }
  const rawActive = url.searchParams.get("is_active")?.trim().toLowerCase();
  const isActive = rawActive === "true" ? true : rawActive === "false" ? false : null;
  const sort = (url.searchParams.get("sort")?.trim() || "name_asc") as ProductSortOrder;
  const limit = Math.min(100, Math.max(1, parseNonNegativeInt(url.searchParams.get("limit"), 24)));
  const offset = parseNonNegativeInt(url.searchParams.get("offset"), 0);

  return runAuthorizedAction({
    cookieValue,
    deps,
    allowedRoles: MANAGER_ROLES,
    unavailableMsg: "Unable to load store catalogue products right now.",
    fn: ({ client, accessToken }) =>
      unwrapApiResult(
        client.GET("/api/v1/admin/products", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: {
            query: {
              q,
              category_id: rawCategoryId,
              tax_category_id: rawTaxCategoryId,
              is_active: isActive,
              sort,
              limit,
              offset,
            },
          },
        }),
      ),
  });
}

export async function handleAdminProductCreatePost(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  return runAuthorizedJsonMutation({
    request,
    cookieValue,
    deps,
    allowedRoles: MANAGER_ROLES,
    unavailableMsg: "Unable to create product right now.",
    successStatus: 201,
    fn: ({ client, accessToken, body }) =>
      unwrapApiResult(
        client.POST("/api/v1/admin/products", {
          headers: { Authorization: `Bearer ${accessToken}` },
          body: body as never,
        }),
      ),
  });
}

export async function handleAdminProductUpdatePatch(
  request: Request,
  productId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  return runAuthorizedJsonMutation({
    request,
    cookieValue,
    deps,
    allowedRoles: MANAGER_ROLES,
    unavailableMsg: "Unable to update product right now.",
    resourceId: productId,
    resourceErrorCode: "INVALID_PRODUCT_ID",
    resourceErrorMessage: "Invalid product identifier.",
    fn: ({ client, accessToken, body }) =>
      unwrapApiResult(
        client.PATCH("/api/v1/admin/products/{product_id}", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { path: { product_id: productId } },
          body: body as never,
        }),
      ),
  });
}

export async function handleAdminProductPricePut(
  request: Request,
  productId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  return runAuthorizedJsonMutation({
    request,
    cookieValue,
    deps,
    allowedRoles: MANAGER_ROLES,
    unavailableMsg: "Unable to update product price and VAT right now.",
    resourceId: productId,
    resourceErrorCode: "INVALID_PRODUCT_ID",
    resourceErrorMessage: "Invalid product identifier.",
    fn: ({ client, accessToken, body }) =>
      unwrapApiResult(
        client.PUT("/api/v1/admin/products/{product_id}/price", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { path: { product_id: productId } },
          body: body as never,
        }),
      ),
  });
}

export async function handleAdminProductImagePost(
  request: Request,
  productId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }
  if (!UUID_PATTERN.test(productId)) {
    return jsonBffError(400, "INVALID_PRODUCT_ID", "Invalid product identifier.");
  }

  let incomingForm: FormData;
  try {
    incomingForm = await request.formData();
  } catch {
    return jsonBffError(400, "INVALID_REQUEST", "Multipart form upload is required.");
  }

  const uploadedFile = incomingForm.get("file");
  if (!(uploadedFile instanceof Blob)) {
    return jsonBffError(400, "MISSING_IMAGE_FILE", "Please attach an image file to upload.");
  }
  if (uploadedFile.size === 0) {
    return jsonBffError(422, "EMPTY_IMAGE_FILE", "Uploaded image file must not be empty.");
  }
  if (uploadedFile.size > MAX_IMAGE_UPLOAD_BYTES) {
    return jsonBffError(
      422,
      "IMAGE_TOO_LARGE",
      "Uploaded image exceeds the 5 MiB maximum upload limit.",
    );
  }
  const normalizedMime = (uploadedFile.type || "").split(";")[0]?.trim().toLowerCase() ?? "";
  if (!ALLOWED_UPLOAD_MIME_TYPES.has(normalizedMime)) {
    return jsonBffError(
      422,
      "UNSUPPORTED_IMAGE_FORMAT",
      "Only JPEG, PNG, and WebP images are supported.",
    );
  }

  const fileBytes =
    typeof uploadedFile.arrayBuffer === "function"
      ? await uploadedFile.arrayBuffer()
      : await new Response(uploadedFile).arrayBuffer();
  const fileName =
    "name" in uploadedFile && typeof uploadedFile.name === "string" && uploadedFile.name
      ? uploadedFile.name
      : "product-image.png";
  const fileType = uploadedFile.type || "application/octet-stream";

  return withAdminSession(
    cookieValue,
    { ...deps, allowedRoles: MANAGER_ROLES },
    async ({ accessToken, apiBaseUrl, fetchImpl }) => {
      const outgoing = new FormData();
      outgoing.append("file", new Blob([fileBytes], { type: fileType }), fileName);

      let backendResponse: Response;
      try {
        backendResponse = await fetchImpl(
          `${apiBaseUrl}/api/v1/admin/products/${productId}/image`,
          {
            method: "POST",
            headers: { Authorization: `Bearer ${accessToken}` },
            body: outgoing,
          },
        );
      } catch (cause) {
        return mapApiClientError(
          toApiClientError({ status: 0, cause }),
          "Unable to upload product image right now.",
        );
      }

      let payload: unknown = null;
      try {
        payload = await backendResponse.json();
      } catch {
        payload = null;
      }

      if (!backendResponse.ok) {
        return mapApiClientError(
          toApiClientError({
            status: backendResponse.status,
            errorBody: payload,
            responseHeaders: backendResponse.headers,
          }),
          "Unable to upload product image right now.",
        );
      }

      return Response.json(payload, {
        status: 200,
        headers: { "Cache-Control": "no-store" },
      });
    },
  );
}

export async function handleAdminProductImageDelete(
  request: Request,
  productId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }
  if (!UUID_PATTERN.test(productId)) {
    return jsonBffError(400, "INVALID_PRODUCT_ID", "Invalid product identifier.");
  }

  return runAuthorizedAction({
    cookieValue,
    deps,
    allowedRoles: MANAGER_ROLES,
    unavailableMsg: "Unable to delete product image right now.",
    fn: ({ client, accessToken }) =>
      unwrapApiResult(
        client.DELETE("/api/v1/admin/products/{product_id}/image", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { path: { product_id: productId } },
        }),
      ),
  });
}

export async function handleAdminTaxCategoriesGet(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const activeOnly = url.searchParams.get("active_only") === "true";
  return runAuthorizedAction({
    cookieValue,
    deps,
    allowedRoles: MANAGER_ROLES,
    unavailableMsg: "Unable to load VAT categories right now.",
    fn: ({ client, accessToken }) =>
      unwrapApiResult(
        client.GET("/api/v1/admin/tax-categories", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { query: { active_only: activeOnly } },
        }),
      ),
  });
}

export async function handleAdminTaxCategoryCreatePost(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  return runAuthorizedJsonMutation({
    request,
    cookieValue,
    deps,
    allowedRoles: ADMIN_ONLY_ROLES,
    unavailableMsg: "Unable to create VAT category right now.",
    successStatus: 201,
    fn: ({ client, accessToken, body }) =>
      unwrapApiResult(
        client.POST("/api/v1/admin/tax-categories", {
          headers: { Authorization: `Bearer ${accessToken}` },
          body: body as never,
        }),
      ),
  });
}

export async function handleAdminTaxCategoryUpdatePatch(
  request: Request,
  taxCategoryId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  return runAuthorizedJsonMutation({
    request,
    cookieValue,
    deps,
    allowedRoles: ADMIN_ONLY_ROLES,
    unavailableMsg: "Unable to update VAT category right now.",
    resourceId: taxCategoryId,
    resourceErrorCode: "INVALID_TAX_CATEGORY_ID",
    resourceErrorMessage: "Invalid VAT category identifier.",
    fn: ({ client, accessToken, body }) =>
      unwrapApiResult(
        client.PATCH("/api/v1/admin/tax-categories/{tax_category_id}", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { path: { tax_category_id: taxCategoryId } },
          body: body as never,
        }),
      ),
  });
}

export async function handlePublicMediaGet(
  pathSegments: string[],
  deps: Pick<BffHandlerDeps, "apiBaseUrl" | "fetch"> = {},
): Promise<Response> {
  const joinedKey = pathSegments.join("/");
  if (!SAFE_MEDIA_PATH_RE.test(joinedKey)) {
    return jsonBffError(404, "MEDIA_NOT_FOUND", "Media asset not found.");
  }

  const apiBaseUrl = (deps.apiBaseUrl ?? getServerApiBaseUrl()).replace(/\/+$/, "");
  const fetchImpl = deps.fetch ?? globalThis.fetch;

  let backendResponse: Response;
  try {
    backendResponse = await fetchImpl(`${apiBaseUrl}/api/v1/media/${joinedKey}`, {
      method: "GET",
      cache: "no-store",
    });
  } catch {
    return jsonBffError(503, "MEDIA_SERVICE_UNAVAILABLE", "Media service unavailable.");
  }

  if (!backendResponse.ok) {
    return jsonBffError(
      backendResponse.status === 404 ? 404 : 503,
      backendResponse.status === 404 ? "MEDIA_NOT_FOUND" : "MEDIA_SERVICE_UNAVAILABLE",
      "Media asset not found.",
    );
  }

  const bytes = await backendResponse.arrayBuffer();
  const contentType = backendResponse.headers.get("Content-Type") || "application/octet-stream";
  return new Response(bytes, {
    status: 200,
    headers: {
      "Content-Type": contentType,
      "Cache-Control":
        backendResponse.headers.get("Cache-Control") || "public, max-age=31536000, immutable",
      "X-Content-Type-Options": "nosniff",
    },
  });
}

function parsePositiveInt(raw: string | null, fallback: number): number {
  if (!raw) {
    return fallback;
  }
  const parsed = Number.parseInt(raw, 10);
  if (!Number.isFinite(parsed) || parsed < 1) {
    return fallback;
  }
  return parsed;
}

export async function handleAdminEnrichmentsGet(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const statusFilter = url.searchParams.get("status")?.trim() || undefined;
  const provider = url.searchParams.get("provider")?.trim() || undefined;
  const marketRelevance = url.searchParams.get("market_relevance")?.trim() || undefined;
  const productId = url.searchParams.get("product_id")?.trim() || undefined;
  if (productId && !UUID_PATTERN.test(productId)) {
    return jsonBffError(400, "INVALID_PRODUCT_ID", "Invalid product identifier.");
  }
  const search = url.searchParams.get("search")?.trim() || undefined;
  const page = parsePositiveInt(url.searchParams.get("page"), 1);
  const pageSize = Math.min(parsePositiveInt(url.searchParams.get("page_size"), 20), 100);

  return runAuthorizedAction({
    cookieValue,
    deps,
    allowedRoles: MANAGER_ROLES,
    unavailableMsg: "Unable to load catalogue enrichment queue right now.",
    fn: ({ client, accessToken }) =>
      unwrapApiResult(
        client.GET("/api/v1/admin/catalogue/enrichments", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: {
            query: {
              ...(statusFilter ? { status: statusFilter as never } : {}),
              ...(provider ? { provider } : {}),
              ...(marketRelevance ? { market_relevance: marketRelevance as never } : {}),
              ...(productId ? { product_id: productId } : {}),
              ...(search ? { search } : {}),
              page,
              page_size: pageSize,
            },
          },
        }),
      ),
  });
}

export async function handleAdminEnrichmentsPost(
  request: Request,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  const idemHeader = request.headers.get("Idempotency-Key")?.trim();
  return runAuthorizedJsonMutation({
    request,
    cookieValue,
    deps,
    allowedRoles: MANAGER_ROLES,
    unavailableMsg: "Unable to stage catalogue enrichment right now.",
    successStatus: 201,
    fn: ({ client, accessToken, body }) =>
      unwrapApiResult(
        client.POST("/api/v1/admin/catalogue/enrichments", {
          headers: {
            Authorization: `Bearer ${accessToken}`,
            ...(idemHeader ? { "Idempotency-Key": idemHeader } : {}),
          },
          body: body as never,
        }),
      ),
  });
}

export async function handleAdminEnrichmentDetailGet(
  enrichmentId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!UUID_PATTERN.test(enrichmentId)) {
    return jsonBffError(400, "INVALID_ENRICHMENT_ID", "Invalid enrichment identifier.");
  }
  return runAuthorizedAction({
    cookieValue,
    deps,
    allowedRoles: MANAGER_ROLES,
    unavailableMsg: "Unable to load catalogue enrichment detail right now.",
    fn: ({ client, accessToken }) =>
      unwrapApiResult(
        client.GET("/api/v1/admin/catalogue/enrichments/{enrichment_id}", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { path: { enrichment_id: enrichmentId } },
        }),
      ),
  });
}

export async function handleAdminEnrichmentReviewPost(
  request: Request,
  enrichmentId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  return runAuthorizedJsonMutation({
    request,
    cookieValue,
    deps,
    allowedRoles: MANAGER_ROLES,
    unavailableMsg: "Unable to submit enrichment review decisions right now.",
    resourceId: enrichmentId,
    resourceErrorCode: "INVALID_ENRICHMENT_ID",
    resourceErrorMessage: "Invalid enrichment identifier.",
    fn: ({ client, accessToken, body }) =>
      unwrapApiResult(
        client.POST("/api/v1/admin/catalogue/enrichments/{enrichment_id}/review", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { path: { enrichment_id: enrichmentId } },
          body: body as never,
        }),
      ),
  });
}

export async function handleAdminEnrichmentRejectPost(
  request: Request,
  enrichmentId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }
  if (!UUID_PATTERN.test(enrichmentId)) {
    return jsonBffError(400, "INVALID_ENRICHMENT_ID", "Invalid enrichment identifier.");
  }
  return runAuthorizedAction({
    cookieValue,
    deps,
    allowedRoles: MANAGER_ROLES,
    unavailableMsg: "Unable to reject remaining enrichment fields right now.",
    fn: ({ client, accessToken }) =>
      unwrapApiResult(
        client.POST("/api/v1/admin/catalogue/enrichments/{enrichment_id}/reject", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { path: { enrichment_id: enrichmentId } },
        }),
      ),
  });
}

export async function handleAdminEnrichmentRetryPost(
  request: Request,
  enrichmentId: string,
  cookieValue: string | undefined,
  deps: BffHandlerDeps = {},
): Promise<Response> {
  if (!validateSameOriginRequest(request)) {
    return jsonBffError(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin requests are not allowed.");
  }
  if (!UUID_PATTERN.test(enrichmentId)) {
    return jsonBffError(400, "INVALID_ENRICHMENT_ID", "Invalid enrichment identifier.");
  }
  return runAuthorizedAction({
    cookieValue,
    deps,
    allowedRoles: MANAGER_ROLES,
    unavailableMsg: "Unable to retry failed enrichment right now.",
    fn: ({ client, accessToken }) =>
      unwrapApiResult(
        client.POST("/api/v1/admin/catalogue/enrichments/{enrichment_id}/retry", {
          headers: { Authorization: `Bearer ${accessToken}` },
          params: { path: { enrichment_id: enrichmentId } },
        }),
      ),
  });
}
