"""Normalization, validation, Irish relevance classification, and diff builder."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlsplit

from app.modules.catalogue.enrichment.barcode import normalize_and_validate_barcode
from app.modules.catalogue.enrichment.models_domain import (
    DEFAULT_ALLOWED_EXTERNAL_IMAGE_HOSTS,
    DEFAULT_ALLOWED_IMAGE_LICENSES,
    OFF_DATABASE_ATTRIBUTION,
    OFF_DATABASE_LICENSE,
    OFF_PROVIDER_NAME,
    EnrichableFieldName,
    EnrichmentFieldReviewStatus,
    EnrichmentFieldValidationStatus,
    ExternalCatalogueProduct,
    ExternalImageCandidate,
    MarketRelevance,
    NormalizedFieldResult,
    StagedFieldProposal,
)

_IRISH_COUNTRY_TAGS = frozenset({"en:ireland", "ireland", "ie", "en:republic-of-ireland"})
_UK_COUNTRY_TAGS = frozenset({"en:united-kingdom", "united-kingdom", "uk", "gb"})

_MAX_NAME_LEN = 200
_MAX_BRAND_LEN = 120
_MAX_DESCRIPTION_LEN = 4000
_MAX_INGREDIENTS_LEN = 8000
_MAX_TAG_LEN = 80
_MAX_TAG_COUNT = 30
_MAX_SERVING_SIZE_LEN = 80

_ALLERGEN_DISPLAY_OVERRIDES: dict[str, str] = {
    "gluten": "Gluten",
    "milk": "Milk",
    "eggs": "Eggs",
    "fish": "Fish",
    "crustaceans": "Crustaceans",
    "molluscs": "Molluscs",
    "peanuts": "Peanuts",
    "nuts": "Tree Nuts",
    "soybeans": "Soybeans",
    "celery": "Celery",
    "mustard": "Mustard",
    "sesame-seeds": "Sesame",
    "sulphur-dioxide-and-sulphites": "Sulphites",
    "lupin": "Lupin",
}
_FRENCH_ALLERGEN_ALIAS: dict[str, str] = {
    "lait": "Milk",
    "oeufs": "Eggs",
    "arachides": "Peanuts",
    "soja": "Soybeans",
    "poisson": "Fish",
    "crustaces": "Crustaceans",
    "mollusques": "Molluscs",
    "fruits-a-coque": "Tree Nuts",
    "celeri": "Celery",
    "moutarde": "Mustard",
    "graines-de-sesame": "Sesame",
}
_ALLOWED_DIETARY_LABELS: dict[str, str] = {
    "en:vegan": "Vegan",
    "en:vegetarian": "Vegetarian",
    "en:gluten-free": "Gluten-Free",
    "en:no-gluten": "Gluten-Free",
    "en:organic": "Organic",
    "en:eu-organic": "Organic",
    "en:irish-organic": "Organic",
    "en:dairy-free": "Dairy-Free",
    "en:lactose-free": "Lactose-Free",
    "en:halal": "Halal",
    "en:kosher": "Kosher",
}

_NUTRIENT_SPECS: tuple[tuple[str, str, str, Decimal | None], ...] = (
    # (off_base_key, internal_key, default_unit, max_grams_per_100)
    ("energy-kj", "energy_kj", "kJ", None),
    ("energy-kcal", "energy_kcal", "kcal", None),
    ("fat", "fat_g", "g", Decimal("100")),
    ("saturated-fat", "saturated_fat_g", "g", Decimal("100")),
    ("carbohydrates", "carbohydrates_g", "g", Decimal("100")),
    ("sugars", "sugars_g", "g", Decimal("100")),
    ("fiber", "fiber_g", "g", Decimal("100")),
    ("proteins", "proteins_g", "g", Decimal("100")),
    ("salt", "salt_g", "g", Decimal("100")),
    ("sodium", "sodium_g", "g", Decimal("100")),
)


@dataclass(frozen=True, slots=True)
class InternalProductSnapshot:
    """Snapshot of current internal catalogue fields for staging and optimistic concurrency."""

    name: str
    brand: str | None
    description: str | None
    ingredients_text: str | None
    allergens: list[str]
    dietary_tags: list[str]
    nutrition_info: dict[str, Any] | None
    image_media_id: str | None
    image_url: str | None

    def to_field_map(self) -> dict[EnrichableFieldName, Any]:
        """Return canonical per-field internal values matching EnrichableFieldName."""
        return {
            EnrichableFieldName.NAME: self.name,
            EnrichableFieldName.BRAND: self.brand,
            EnrichableFieldName.DESCRIPTION: self.description,
            EnrichableFieldName.INGREDIENTS_TEXT: self.ingredients_text,
            EnrichableFieldName.ALLERGENS: list(self.allergens),
            EnrichableFieldName.DIETARY_TAGS: list(self.dietary_tags),
            EnrichableFieldName.NUTRITION_INFO: self.nutrition_info,
            EnrichableFieldName.IMAGE: {
                "image_media_id": self.image_media_id,
                "image_url": self.image_url,
            },
        }


def _clean_str_list(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            continue
        cleaned = item.strip().lower()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


def classify_irish_market_relevance(countries_tags: Sequence[str] | None) -> MarketRelevance:
    """Classify Irish market relevance strictly from declared sales countries (never barcode)."""
    if not countries_tags:
        return MarketRelevance.UNKNOWN
    normalized = {tag.strip().lower() for tag in countries_tags if tag and tag.strip()}
    if not normalized:
        return MarketRelevance.UNKNOWN
    if normalized & _IRISH_COUNTRY_TAGS:
        return MarketRelevance.IRISH_MARKET
    if normalized & _UK_COUNTRY_TAGS:
        return MarketRelevance.UK_AND_COMMON_MARKET
    return MarketRelevance.NON_IRISH_KNOWN


def _pick_first_text(raw: dict[str, Any], keys: Sequence[str]) -> str | None:
    for key in keys:
        val = raw.get(key)
        if isinstance(val, str):
            cleaned = " ".join(val.split()).strip()
            if cleaned:
                return cleaned
    return None


def _normalize_text_field(
    value: str | None,
    *,
    field_label: str,
    max_length: int,
) -> NormalizedFieldResult:
    if value is None:
        return NormalizedFieldResult(None, EnrichmentFieldValidationStatus.MISSING)
    if len(value) > max_length:
        return NormalizedFieldResult(
            None,
            EnrichmentFieldValidationStatus.INVALID,
            (f"{field_label} exceeds maximum length of {max_length} characters.",),
        )
    return NormalizedFieldResult(value, EnrichmentFieldValidationStatus.VALID)


def _normalize_brand(raw: dict[str, Any]) -> NormalizedFieldResult:
    brands_raw = _pick_first_text(raw, ("brands",))
    if brands_raw is None:
        return NormalizedFieldResult(None, EnrichmentFieldValidationStatus.MISSING)
    primary = brands_raw.split(",")[0].strip()
    if not primary:
        return NormalizedFieldResult(None, EnrichmentFieldValidationStatus.MISSING)
    if len(primary) > _MAX_BRAND_LEN:
        return NormalizedFieldResult(
            None,
            EnrichmentFieldValidationStatus.INVALID,
            (f"Brand exceeds maximum length of {_MAX_BRAND_LEN} characters.",),
        )
    return NormalizedFieldResult(primary, EnrichmentFieldValidationStatus.VALID)


def _normalize_allergens(raw: dict[str, Any]) -> NormalizedFieldResult:
    tags = _clean_str_list(raw.get("allergens_tags"))
    if not tags:
        return NormalizedFieldResult(None, EnrichmentFieldValidationStatus.MISSING)
    cleaned: list[str] = []
    seen_lower: set[str] = set()
    for tag in tags:
        lang, _, slug = tag.partition(":")
        token = slug if _ else lang
        if lang == "fr" and token in _FRENCH_ALLERGEN_ALIAS:
            label = _FRENCH_ALLERGEN_ALIAS[token]
        elif token in _ALLERGEN_DISPLAY_OVERRIDES:
            label = _ALLERGEN_DISPLAY_OVERRIDES[token]
        else:
            label = token.replace("-", " ").strip().title()
        if not label or len(label) > _MAX_TAG_LEN:
            continue
        key = label.lower()
        if key not in seen_lower:
            seen_lower.add(key)
            cleaned.append(label)
    if not cleaned:
        return NormalizedFieldResult(None, EnrichmentFieldValidationStatus.MISSING)
    if len(cleaned) > _MAX_TAG_COUNT:
        return NormalizedFieldResult(
            None,
            EnrichmentFieldValidationStatus.INVALID,
            (f"Allergen count exceeds maximum of {_MAX_TAG_COUNT} entries.",),
        )
    return NormalizedFieldResult(cleaned, EnrichmentFieldValidationStatus.VALID)


def _normalize_dietary_tags(raw: dict[str, Any]) -> NormalizedFieldResult:
    labels = _clean_str_list(raw.get("labels_tags"))
    if not labels:
        return NormalizedFieldResult(None, EnrichmentFieldValidationStatus.MISSING)
    mapped: list[str] = []
    seen: set[str] = set()
    for tag in labels:
        display = _ALLOWED_DIETARY_LABELS.get(tag)
        if display and display not in seen:
            seen.add(display)
            mapped.append(display)
    if not mapped:
        return NormalizedFieldResult(None, EnrichmentFieldValidationStatus.MISSING)
    return NormalizedFieldResult(mapped, EnrichmentFieldValidationStatus.VALID)


def _to_decimal_safe(raw_value: Any) -> Decimal | None:
    if isinstance(raw_value, bool) or raw_value is None:
        return None
    if not isinstance(raw_value, (int, float, Decimal, str)):
        return None
    try:
        dec = Decimal(str(raw_value).strip())
    except InvalidOperation:
        return None
    if not dec.is_finite():
        return None
    return dec


def _format_decimal(value: Decimal) -> str:
    normalized = value.normalize()
    text = format(normalized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _normalize_nutrition(raw: dict[str, Any]) -> NormalizedFieldResult:
    nutriments = raw.get("nutriments")
    if not isinstance(nutriments, dict) or not nutriments:
        return NormalizedFieldResult(None, EnrichmentFieldValidationStatus.MISSING)

    per_basis = str(raw.get("nutrition_data_per") or "100g").strip().lower()
    source_basis = "100ml" if per_basis == "100ml" else "100g"
    suffix = (
        "_100ml"
        if source_basis == "100ml" and any(str(k).endswith("_100ml") for k in nutriments)
        else "_100g"
    )

    per_100: dict[str, str] = {}
    source_units: dict[str, str] = {}
    source_values: dict[str, str] = {}
    errors: list[str] = []

    for off_key, out_key, default_unit, max_grams in _NUTRIENT_SPECS:
        raw_val = nutriments.get(f"{off_key}{suffix}")
        if raw_val is None and suffix != "_100g":
            raw_val = nutriments.get(f"{off_key}_100g")
        if raw_val is None:
            continue

        dec_val = _to_decimal_safe(raw_val)
        if dec_val is None:
            errors.append(f"Invalid numeric value for {off_key}.")
            continue
        if dec_val < Decimal("0"):
            errors.append(f"Negative value is invalid for {off_key}.")
            continue

        unit_raw = nutriments.get(f"{off_key}_unit")
        unit = (
            str(unit_raw).strip()
            if isinstance(unit_raw, str) and unit_raw.strip()
            else default_unit
        )
        logical_name = out_key.removesuffix("_g")
        source_units[logical_name] = unit
        source_values[logical_name] = _format_decimal(dec_val)

        converted = dec_val
        if max_grams is not None and unit.lower() == "mg":
            converted = dec_val / Decimal("1000")
        elif max_grams is not None and unit.lower() not in {"g", "gram", "grams"}:
            errors.append(f"Unsupported unit '{unit}' for {off_key}.")
            continue

        if max_grams is not None and converted > max_grams:
            errors.append(f"{off_key} exceeds {max_grams}g per {source_basis}.")
            continue

        per_100[out_key] = _format_decimal(converted)

    if errors:
        return NormalizedFieldResult(
            None,
            EnrichmentFieldValidationStatus.INVALID,
            tuple(errors),
        )
    if not per_100:
        return NormalizedFieldResult(None, EnrichmentFieldValidationStatus.MISSING)

    serving_size = _pick_first_text(raw, ("serving_size",))
    if serving_size and len(serving_size) > _MAX_SERVING_SIZE_LEN:
        serving_size = serving_size[:_MAX_SERVING_SIZE_LEN]

    payload: dict[str, Any] = {
        "source_basis": source_basis,
        "per_100": per_100,
        "source_units": source_units,
        "source_values": source_values,
    }
    if serving_size:
        payload["serving_size"] = serving_size

    return NormalizedFieldResult(payload, EnrichmentFieldValidationStatus.VALID)


def _evaluate_image_candidate(
    raw: dict[str, Any],
    *,
    allow_external_images: bool,
    allowed_image_hosts: frozenset[str],
    allowed_image_licenses: frozenset[str],
) -> tuple[NormalizedFieldResult, ExternalImageCandidate | None]:
    raw_url = _pick_first_text(raw, ("image_front_url", "image_url"))
    if raw_url is None:
        return (
            NormalizedFieldResult(None, EnrichmentFieldValidationStatus.MISSING),
            None,
        )

    parsed = urlsplit(raw_url)
    host = (parsed.hostname or "").lower()
    raw_license = _pick_first_text(raw, ("image_license", "images_license"))
    normalized_license = raw_license.lower() if raw_license else None
    attribution = _pick_first_text(raw, ("image_attribution", "attribution"))

    candidate = ExternalImageCandidate(
        url=raw_url,
        host=host,
        license_id=normalized_license,
        attribution=attribution,
    )

    if parsed.scheme != "https" or not host or host not in allowed_image_hosts:
        return (
            NormalizedFieldResult(
                None,
                EnrichmentFieldValidationStatus.UNAVAILABLE,
                ("External image URL must use HTTPS and an allowlisted provider host.",),
                metadata={"source_url": raw_url, "host": host},
            ),
            candidate,
        )

    if not allow_external_images:
        return (
            NormalizedFieldResult(
                None,
                EnrichmentFieldValidationStatus.UNAVAILABLE,
                ("External image ingestion is disabled by store configuration.",),
                metadata={
                    "source_url": raw_url,
                    "source_license": normalized_license,
                    "source_attribution": attribution,
                },
            ),
            candidate,
        )

    if (
        not normalized_license
        or normalized_license not in allowed_image_licenses
        or not attribution
    ):
        return (
            NormalizedFieldResult(
                None,
                EnrichmentFieldValidationStatus.UNAVAILABLE,
                ("Image lacks verified open license or attribution metadata.",),
                metadata={
                    "source_url": raw_url,
                    "source_license": normalized_license,
                    "source_attribution": attribution,
                },
            ),
            candidate,
        )

    return (
        NormalizedFieldResult(
            {"source_url": raw_url, "source_license": normalized_license},
            EnrichmentFieldValidationStatus.VALID,
            metadata={
                "source_provider": OFF_PROVIDER_NAME,
                "source_url": raw_url,
                "source_license": normalized_license,
                "source_attribution": attribution,
            },
        ),
        candidate,
    )


def normalize_openfoodfacts_product(
    *,
    raw_product: dict[str, Any],
    requested_barcode: str,
    allow_external_images: bool = False,
    allowed_image_hosts: frozenset[str] = DEFAULT_ALLOWED_EXTERNAL_IMAGE_HOSTS,
    allowed_image_licenses: frozenset[str] = DEFAULT_ALLOWED_IMAGE_LICENSES,
) -> ExternalCatalogueProduct:
    """Normalize and validate an Open Food Facts product dictionary without side effects."""
    raw_code = str(raw_product.get("code") or requested_barcode).strip()
    normalized_code = normalize_and_validate_barcode(raw_code or requested_barcode).normalized

    sales_markets_tags = _clean_str_list(raw_product.get("countries_tags"))
    source_countries_raw = _pick_first_text(raw_product, ("countries",))
    product_origin_tags = _clean_str_list(raw_product.get("origins_tags"))
    manufacturing_places_raw = _pick_first_text(raw_product, ("manufacturing_places",))
    market_relevance = classify_irish_market_relevance(sales_markets_tags)

    name_res = _normalize_text_field(
        _pick_first_text(raw_product, ("product_name_en", "product_name")),
        field_label="Product name",
        max_length=_MAX_NAME_LEN,
    )
    brand_res = _normalize_brand(raw_product)
    description_res = _normalize_text_field(
        _pick_first_text(raw_product, ("generic_name_en", "generic_name")),
        field_label="Description",
        max_length=_MAX_DESCRIPTION_LEN,
    )
    ingredients_res = _normalize_text_field(
        _pick_first_text(raw_product, ("ingredients_text_en", "ingredients_text")),
        field_label="Ingredients",
        max_length=_MAX_INGREDIENTS_LEN,
    )
    allergens_res = _normalize_allergens(raw_product)
    dietary_res = _normalize_dietary_tags(raw_product)
    nutrition_res = _normalize_nutrition(raw_product)
    image_res, image_candidate = _evaluate_image_candidate(
        raw_product,
        allow_external_images=allow_external_images,
        allowed_image_hosts=allowed_image_hosts,
        allowed_image_licenses=allowed_image_licenses,
    )

    return ExternalCatalogueProduct(
        provider=OFF_PROVIDER_NAME,
        provider_product_id=normalized_code,
        barcode=normalized_code,
        database_license=OFF_DATABASE_LICENSE,
        database_attribution=OFF_DATABASE_ATTRIBUTION,
        market_relevance=market_relevance,
        sales_markets_tags=sales_markets_tags,
        source_countries_raw=source_countries_raw,
        product_origin_tags=product_origin_tags,
        manufacturing_places_raw=manufacturing_places_raw,
        field_results={
            EnrichableFieldName.NAME: name_res,
            EnrichableFieldName.BRAND: brand_res,
            EnrichableFieldName.DESCRIPTION: description_res,
            EnrichableFieldName.INGREDIENTS_TEXT: ingredients_res,
            EnrichableFieldName.ALLERGENS: allergens_res,
            EnrichableFieldName.DIETARY_TAGS: dietary_res,
            EnrichableFieldName.NUTRITION_INFO: nutrition_res,
            EnrichableFieldName.IMAGE: image_res,
        },
        image_candidate=image_candidate,
    )


def build_enrichment_field_diffs(
    external: ExternalCatalogueProduct,
    internal: InternalProductSnapshot,
) -> list[StagedFieldProposal]:
    """Compute field-level staged proposals comparing current internal values against external."""
    internal_map = internal.to_field_map()
    proposals: list[StagedFieldProposal] = []
    for field_name in EnrichableFieldName:
        result = external.field_results.get(
            field_name,
            NormalizedFieldResult(None, EnrichmentFieldValidationStatus.MISSING),
        )
        review_status = (
            EnrichmentFieldReviewStatus.PENDING
            if result.validation_status == EnrichmentFieldValidationStatus.VALID
            else EnrichmentFieldReviewStatus.INVALID
        )
        proposals.append(
            StagedFieldProposal(
                field_name=field_name,
                existing_value=internal_map[field_name],
                proposed_value=(
                    result.value
                    if result.validation_status == EnrichmentFieldValidationStatus.VALID
                    else None
                ),
                validation_status=result.validation_status,
                validation_errors=result.validation_errors,
                review_status=review_status,
                field_metadata=result.metadata,
            )
        )
    return proposals
