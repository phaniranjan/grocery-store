function resolveExpectedOrigin(request: Request): string | null {
  const forwardedHost = request.headers.get("x-forwarded-host")?.split(",")[0]?.trim();
  const host = forwardedHost || request.headers.get("host")?.split(",")[0]?.trim();

  if (host) {
    const forwardedProto = request.headers.get("x-forwarded-proto")?.split(",")[0]?.trim();
    let fallbackProto = "https";
    try {
      fallbackProto = new URL(request.url).protocol.replace(":", "");
    } catch {
      fallbackProto = "https";
    }
    const proto = forwardedProto || fallbackProto;
    return `${proto}://${host}`;
  }

  try {
    return new URL(request.url).origin;
  } catch {
    return null;
  }
}

export function validateSameOriginRequest(request: Request): boolean {
  const rawOrigin = request.headers.get("origin");
  if (!rawOrigin) {
    return false;
  }

  let parsedOrigin: string;
  try {
    parsedOrigin = new URL(rawOrigin).origin;
  } catch {
    return false;
  }

  const expectedOrigin = resolveExpectedOrigin(request);
  if (!expectedOrigin) {
    return false;
  }

  return parsedOrigin === expectedOrigin;
}
