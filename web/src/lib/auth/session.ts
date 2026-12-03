import { createCipheriv, createDecipheriv, createHash, randomBytes } from "node:crypto";

export const MAX_SESSION_COOKIE_BYTES = 3800;

const DEV_SESSION_SECRET = "dev-insecure-web-session-secret-change-in-prod-32chars";
const MIN_PROD_SECRET_LENGTH = 32;
const AES_ALGORITHM = "aes-256-gcm";
const IV_BYTES = 12;
const AUTH_TAG_BYTES = 16;

export interface StoredSession {
  at: string;
  rt: string;
  exp: number;
}

export interface SessionKeyring {
  activeVersion: string;
  keys: Record<string, string>;
}

export interface SessionCookieOptions {
  httpOnly: true;
  secure: boolean;
  sameSite: "lax";
  path: "/";
  maxAge: number;
}

export function isProductionRuntime(): boolean {
  const appEnv = process.env.APP_ENV?.trim() || process.env.NEXT_PUBLIC_APP_ENV?.trim();
  if (appEnv) {
    return appEnv === "production";
  }
  return process.env.NODE_ENV === "production";
}

export function getSessionCookieName(isProduction: boolean = isProductionRuntime()): string {
  return isProduction ? "__Host-grocery_session" : "grocery_session";
}

export function buildSessionCookieOptions(params: {
  maxAgeSeconds: number;
  isProduction?: boolean;
}): SessionCookieOptions {
  const isProd = params.isProduction ?? isProductionRuntime();
  return {
    httpOnly: true,
    secure: isProd,
    sameSite: "lax",
    path: "/",
    maxAge: Math.max(0, Math.floor(params.maxAgeSeconds)),
  };
}

export function serializeSetCookieHeader(
  name: string,
  value: string,
  options: SessionCookieOptions,
): string {
  const segments = [
    `${name}=${value}`,
    `Path=${options.path}`,
    `Max-Age=${options.maxAge}`,
    "HttpOnly",
    "SameSite=Lax",
  ];
  if (options.secure) {
    segments.push("Secure");
  }
  return segments.join("; ");
}

export function resolveSessionKeyring(): SessionKeyring {
  const isProd = isProductionRuntime();
  const activeVersion = process.env.WEB_SESSION_KEY_VERSION?.trim() || "v1";
  const rawSecret = process.env.WEB_SESSION_SECRET?.trim();

  let activeSecret: string;
  if (!rawSecret) {
    if (isProd) {
      throw new Error("WEB_SESSION_SECRET must be configured in production.");
    }
    activeSecret = DEV_SESSION_SECRET;
  } else {
    if (
      isProd &&
      (rawSecret.length < MIN_PROD_SECRET_LENGTH || rawSecret === DEV_SESSION_SECRET)
    ) {
      throw new Error(
        "WEB_SESSION_SECRET must be a strong non-default secret (>=32 chars) in production.",
      );
    }
    activeSecret = rawSecret;
  }

  const keys: Record<string, string> = { [activeVersion]: activeSecret };
  const rawPrevious = process.env.WEB_SESSION_PREVIOUS_SECRETS?.trim();
  if (rawPrevious) {
    try {
      const parsed = JSON.parse(rawPrevious) as Record<string, unknown>;
      for (const [ver, sec] of Object.entries(parsed)) {
        if (typeof sec === "string" && sec.trim().length > 0) {
          keys[ver] = sec.trim();
        }
      }
    } catch {
      throw new Error("WEB_SESSION_PREVIOUS_SECRETS must be valid JSON mapping versions to secrets.");
    }
  }

  return { activeVersion, keys };
}

function deriveAesKey(secret: string): Buffer {
  return createHash("sha256").update(secret, "utf8").digest();
}

export function sealSessionCookie(
  session: StoredSession,
  options: { keyring?: SessionKeyring } = {},
): string {
  const keyring = options.keyring ?? resolveSessionKeyring();
  const activeSecret = keyring.keys[keyring.activeVersion];
  if (!activeSecret) {
    throw new Error(`Missing secret for active key version "${keyring.activeVersion}".`);
  }

  const key = deriveAesKey(activeSecret);
  const iv = randomBytes(IV_BYTES);
  const cipher = createCipheriv(AES_ALGORITHM, key, iv);
  const plaintext = Buffer.from(JSON.stringify(session), "utf8");
  const encrypted = Buffer.concat([cipher.update(plaintext), cipher.final()]);
  const tag = cipher.getAuthTag();

  const token = [
    keyring.activeVersion,
    iv.toString("base64url"),
    tag.toString("base64url"),
    encrypted.toString("base64url"),
  ].join(".");

  if (Buffer.byteLength(token, "utf8") > MAX_SESSION_COOKIE_BYTES) {
    throw new Error("Sealed session cookie exceeds maximum safe browser cookie size.");
  }

  return token;
}

export function unsealSessionCookie(
  cookieValue: string | undefined,
  options: { keyring?: SessionKeyring; nowSeconds?: number } = {},
): StoredSession | null {
  if (!cookieValue) {
    return null;
  }

  const parts = cookieValue.split(".");
  if (parts.length !== 4) {
    return null;
  }

  const [version, ivB64, tagB64, ciphertextB64] = parts;
  if (!version || !ivB64 || !tagB64 || !ciphertextB64) {
    return null;
  }

  const keyring = options.keyring ?? resolveSessionKeyring();
  const secret = keyring.keys[version];
  if (!secret) {
    return null;
  }

  try {
    const iv = Buffer.from(ivB64, "base64url");
    const tag = Buffer.from(tagB64, "base64url");
    const ciphertext = Buffer.from(ciphertextB64, "base64url");
    if (iv.length !== IV_BYTES || tag.length !== AUTH_TAG_BYTES) {
      return null;
    }

    const decipher = createDecipheriv(AES_ALGORITHM, deriveAesKey(secret), iv);
    decipher.setAuthTag(tag);
    const decrypted = Buffer.concat([decipher.update(ciphertext), decipher.final()]);
    const parsed = JSON.parse(decrypted.toString("utf8")) as Partial<StoredSession>;

    if (
      typeof parsed.at !== "string" ||
      typeof parsed.rt !== "string" ||
      typeof parsed.exp !== "number" ||
      !Number.isFinite(parsed.exp)
    ) {
      return null;
    }

    const nowSec = options.nowSeconds ?? Math.floor(Date.now() / 1000);
    if (parsed.exp <= nowSec) {
      return null;
    }

    return {
      at: parsed.at,
      rt: parsed.rt,
      exp: parsed.exp,
    };
  } catch {
    return null;
  }
}
