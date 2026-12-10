import createClient, { type Client } from "openapi-fetch";
import { toApiClientError } from "@/lib/api/errors";
import type { paths } from "@/lib/api/generated/schema";
import { getApiBaseUrl } from "@/lib/env";
import { attachCorrelationHeaders, getActiveCorrelationId } from "@/lib/observability";

export type ApiClient = Client<paths>;

export interface CreateApiClientOptions {
  baseUrl?: string;
  fetch?: typeof globalThis.fetch;
  headers?: HeadersInit;
  correlationId?: string | null;
}

export function createApiClient(options: CreateApiClientOptions = {}): ApiClient {
  const resolvedBaseUrl = (options.baseUrl ?? getApiBaseUrl()).replace(/\/+$/, "");
  const baseFetch = options.fetch ?? globalThis.fetch;
  const wrappedFetch: typeof globalThis.fetch = async (input, init) => {
    const resolvedCorr = options.correlationId ?? getActiveCorrelationId();
    if (!resolvedCorr) {
      return baseFetch(input, init);
    }
    if (input instanceof Request) {
      const mergedHeaders = attachCorrelationHeaders(input.headers, resolvedCorr);
      const nextRequest = new Request(input, { headers: mergedHeaders });
      return baseFetch(nextRequest, init);
    }
    const mergedHeaders = attachCorrelationHeaders(init?.headers, resolvedCorr);
    return baseFetch(input, { ...init, headers: mergedHeaders });
  };

  return createClient<paths>({
    baseUrl: resolvedBaseUrl,
    fetch: wrappedFetch,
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
