import createClient, { type Client } from "openapi-fetch";
import { toApiClientError } from "@/lib/api/errors";
import type { paths } from "@/lib/api/generated/schema";
import { getApiBaseUrl } from "@/lib/env";

export type ApiClient = Client<paths>;

export interface CreateApiClientOptions {
  baseUrl?: string;
  fetch?: typeof globalThis.fetch;
  headers?: HeadersInit;
}

export function createApiClient(options: CreateApiClientOptions = {}): ApiClient {
  const resolvedBaseUrl = (options.baseUrl ?? getApiBaseUrl()).replace(/\/+$/, "");

  return createClient<paths>({
    baseUrl: resolvedBaseUrl,
    ...(options.fetch ? { fetch: options.fetch } : {}),
    ...(options.headers ? { headers: options.headers } : {}),
  });
}

export async function unwrapApiResult<TData>(
  requestPromise: Promise<{
    data?: TData;
    error?: unknown;
    response: Response;
  }>,
): Promise<TData> {
  let result: { data?: TData; error?: unknown; response: Response };
  try {
    result = await requestPromise;
  } catch (cause) {
    throw toApiClientError({ status: 0, cause });
  }

  if (!result.response.ok || result.error !== undefined) {
    throw toApiClientError({
      status: result.response.status,
      errorBody: result.error,
      responseHeaders: result.response.headers,
    });
  }

  return result.data as TData;
}
