import re

_SEPARATOR_RE = re.compile(r"[\s().-]+")
_IRISH_NATIONAL_RE = re.compile(r"^0([1-9]\d{6,9})$")
_IRISH_E164_RE = re.compile(r"^\+353[1-9]\d{6,9}$")
_INTERNATIONAL_E164_RE = re.compile(r"^\+[1-9]\d{6,14}$")

PHONE_FORMAT_ERROR = (
    "Invalid phone number format. Enter an Irish number (e.g. 087 123 4567 or +353871234567) "
    "or an international E.164 number (e.g. +44 7700 900077)."
)


def normalize_and_validate_phone(value: object) -> str:
    """Normalize and validate an Irish or international E.164 phone number."""
    if not isinstance(value, str):
        raise ValueError("Phone number must be a string.")

    stripped = value.strip()
    if not stripped:
        raise ValueError("Phone number is required.")
    if len(stripped) > 32:
        raise ValueError("Phone number must be 32 characters or fewer.")

    compact = _SEPARATOR_RE.sub("", stripped)
    if compact.startswith("00"):
        compact = f"+{compact[2:]}"

    irish_national = _IRISH_NATIONAL_RE.fullmatch(compact)
    if irish_national:
        normalized = f"+353{irish_national.group(1)}"
    elif compact.startswith("+"):
        normalized = compact
    else:
        raise ValueError(PHONE_FORMAT_ERROR)

    if normalized.startswith("+353"):
        if not _IRISH_E164_RE.fullmatch(normalized):
            raise ValueError(PHONE_FORMAT_ERROR)
    elif not _INTERNATIONAL_E164_RE.fullmatch(normalized):
        raise ValueError(PHONE_FORMAT_ERROR)

    return normalized
