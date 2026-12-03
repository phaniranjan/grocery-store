import re

_EIRCODE_REGEX = re.compile(r"^(?:[AC-FHKNPRTV-Y][0-9]{2}|D6W)\s?[0-9AC-FHKNPRTV-Y]{4}$")


def normalize_and_validate_eircode(value: str) -> str:
    """Validate an Irish Eircode and normalize it to uppercase 'XXX YYYY' form."""
    collapsed_ws = re.sub(r"\s+", " ", value.strip().upper())
    if not _EIRCODE_REGEX.match(collapsed_ws):
        raise ValueError("Invalid Irish Eircode format (expected e.g. 'D02 X285')")
    compact = collapsed_ws.replace(" ", "")
    return f"{compact[:3]} {compact[3:]}"
