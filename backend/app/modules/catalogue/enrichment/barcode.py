"""Strict GS1 consumer barcode normalization, leading-zero preservation, and checksum checks."""

from dataclasses import dataclass
from enum import StrEnum

from app.core.exceptions import ValidationDomainError


class BarcodeFormat(StrEnum):
    """Supported retail consumer GTIN symbologies."""

    EAN_8 = "EAN_8"
    UPC_A = "UPC_A"
    EAN_13 = "EAN_13"


@dataclass(frozen=True, slots=True)
class NormalizedBarcode:
    """Validated retail barcode preserving exact string digits and canonical lookup variants."""

    raw_input: str
    normalized: str
    format: BarcodeFormat
    lookup_candidates: tuple[str, ...]


def compute_gs1_check_digit(payload_digits: str) -> int:
    """Compute GS1 Mod-10 check digit for payload digits (7, 11, or 12 digits)."""
    total = 0
    for index, ch in enumerate(reversed(payload_digits)):
        weight = 3 if index % 2 == 0 else 1
        total += int(ch) * weight
    return (10 - (total % 10)) % 10


def normalize_and_validate_barcode(value: str) -> NormalizedBarcode:
    """Validate consumer GTIN format (EAN-8, UPC-A, EAN-13), preserving leading zeros."""
    cleaned = value.strip().replace("-", "").replace(" ", "")
    if not cleaned:
        raise ValidationDomainError("Barcode must not be blank.")
    if not cleaned.isascii() or not cleaned.isdigit():
        raise ValidationDomainError("Barcode must contain ASCII digits only.")

    length = len(cleaned)
    if length == 14:
        raise ValidationDomainError(
            "GTIN-14 / ITF-14 outer case barcodes are not supported; provide an 8-digit EAN-8, "
            "12-digit UPC-A, or 13-digit EAN-13 consumer barcode."
        )
    if length == 8:
        barcode_format = BarcodeFormat.EAN_8
        candidates: tuple[str, ...] = (cleaned,)
    elif length == 12:
        barcode_format = BarcodeFormat.UPC_A
        candidates = (cleaned, f"0{cleaned}")
    elif length == 13:
        barcode_format = BarcodeFormat.EAN_13
        candidates = (cleaned, cleaned[1:]) if cleaned.startswith("0") else (cleaned,)
    else:
        raise ValidationDomainError(
            "Barcode length must be 8 (EAN-8), 12 (UPC-A), or 13 (EAN-13) digits."
        )

    expected_check_digit = compute_gs1_check_digit(cleaned[:-1])
    actual_check_digit = int(cleaned[-1])
    if actual_check_digit != expected_check_digit:
        raise ValidationDomainError("Barcode failed GS1 Mod-10 checksum validation.")

    return NormalizedBarcode(
        raw_input=value,
        normalized=cleaned,
        format=barcode_format,
        lookup_candidates=candidates,
    )


def barcodes_match(left: str, right: str) -> bool:
    """Return True when two validated consumer barcodes represent the same GS1 identifier."""
    try:
        left_norm = normalize_and_validate_barcode(left)
        right_norm = normalize_and_validate_barcode(right)
    except ValidationDomainError:
        return False
    return bool(set(left_norm.lookup_candidates) & set(right_norm.lookup_candidates))
