const SEPARATOR_REGEX = /[\s().-]+/g;
const IRISH_NATIONAL_REGEX = /^0([1-9]\d{6,9})$/;
const IRISH_E164_REGEX = /^\+353[1-9]\d{6,9}$/;
const INTERNATIONAL_E164_REGEX = /^\+[1-9]\d{6,14}$/;

export const PHONE_VALIDATION_MESSAGE =
  "Enter a valid Irish (e.g. 087 123 4567 or +353871234567) or international phone number (e.g. +44 7700 900077).";

/**
 * Normalizes and validates Irish national/E.164 and international E.164 phone inputs.
 */
export function normalizeAndValidatePhone(
  raw: string,
): { ok: true; normalized: string } | { ok: false; message: string } {
  const trimmed = raw.trim();
  if (!trimmed) {
    return { ok: false, message: "Phone number is required." };
  }
  if (trimmed.length > 32) {
    return { ok: false, message: "Phone number must be 32 characters or fewer." };
  }

  let compact = trimmed.replace(SEPARATOR_REGEX, "");
  if (compact.startsWith("00")) {
    compact = `+${compact.slice(2)}`;
  }

  const irishMatch = IRISH_NATIONAL_REGEX.exec(compact);
  const normalized = irishMatch
    ? `+353${irishMatch[1]}`
    : compact.startsWith("+")
      ? compact
      : null;

  if (!normalized) {
    return { ok: false, message: PHONE_VALIDATION_MESSAGE };
  }

  if (normalized.startsWith("+353")) {
    if (!IRISH_E164_REGEX.test(normalized)) {
      return { ok: false, message: PHONE_VALIDATION_MESSAGE };
    }
  } else if (!INTERNATIONAL_E164_REGEX.test(normalized)) {
    return { ok: false, message: PHONE_VALIDATION_MESSAGE };
  }

  return { ok: true, normalized };
}
