import { createCipheriv, createDecipheriv, createHash, randomBytes } from "node:crypto";
import type { UserRole } from "@/lib/auth/roles";
import {
  buildSessionCookieOptions,
  getSessionCookieName,
  isProductionRuntime,
  serializeSetCookieHeader,
  type SessionCookieOptions,
} from "@/lib/auth/cookie-config";

export {
  buildSessionCookieOptions,
  getSessionCookieName,
  isProductionRuntime,
  serializeSetCookieHeader,
  type SessionCookieOptions,
};

export const MAX_SESSION_COOKIE_BYTES = 3800;
export const DEFAULT_REFRESH_TTL_SECONDS = 30 * 24 * 60 * 60;
const ACCESS_REFRESH_LEEWAY_SECONDS = 30;

const DEV_SESSION_SECRET = "dev-insecure-web-session-secret-change-in-prod-32chars";
const MIN_PROD_SECRET_LENGTH = 32;
const AES_ALGORITHM = "aes-256-gcm";
const IV_BYTES = 12;
const AUTH_TAG_BYTES = 16;

export interface StoredSession {
  at: string;
  rt: string;
  exp: number;
  rexp?: number;
  role?: UserRole;
}

export interface SessionKeyring {
  activeVersion: string;
  keys: Record<string, string>;
}

export function isAccessTokenExpired(
  session: Pick<StoredSession, "exp">,
  nowSeconds: number = Math.floor(Date.now() / 1000),
  leewaySeconds: number = ACCESS_REFRESH_LEEWAY_SECONDS,
): boolean {
  return session.exp <= nowSeconds + leewaySeconds;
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
      throw new Error(
        "WEB_SESSION_PREVIOUS_SECRETS must be valid JSON mapping versions to secrets.",
      );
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
    const hardExpiry =
      typeof parsed.rexp === "number" && Number.isFinite(parsed.rexp)
        ? parsed.rexp
        : parsed.exp;

    if (hardExpiry <= nowSec) {
      return null;
    }

    const validRoles = new Set(["CUSTOMER", "PICKER_STAFF", "STORE_MANAGER", "ADMIN"]);
    const role =
      typeof parsed.role === "string" && validRoles.has(parsed.role)
        ? (parsed.role as UserRole)
        : undefined;

    return {
      at: parsed.at,
      rt: parsed.rt,
      exp: parsed.exp,
      ...(typeof parsed.rexp === "number" && Number.isFinite(parsed.rexp)
        ? { rexp: parsed.rexp }
        : {}),
      ...(role ? { role } : {}),
    };
  } catch {
    return null;
  }
}
