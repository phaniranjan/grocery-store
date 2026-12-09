import httpx
import pytest
from app.core.exceptions import (
    ExternalServiceUnavailableError,
    RateLimitExceededError,
    ValidationDomainError,
)
from app.modules.auth.rate_limiter import InMemorySlidingWindowRateLimiter
from app.modules.catalogue.enrichment.barcode import (
    BarcodeFormat,
    barcodes_match,
    normalize_and_validate_barcode,
)
from app.modules.catalogue.enrichment.models_domain import (
    OFF_DATABASE_LICENSE,
    EnrichableFieldName,
    EnrichmentFieldReviewStatus,
    EnrichmentFieldValidationStatus,
    MarketRelevance,
)
from app.modules.catalogue.enrichment.normalizer import (
    InternalProductSnapshot,
    build_enrichment_field_diffs,
    classify_irish_market_relevance,
    normalize_openfoodfacts_product,
)
from app.modules.catalogue.enrichment.provider import (
    OpenFoodFactsProvider,
    ProviderLookupOutcome,
)

pytestmark = pytest.mark.unit


class TestBarcodeNormalizationAndValidation:
    def test_validates_ean13_with_irish_prefix_and_preserves_leading_zeros(self) -> None:
        ean13 = normalize_and_validate_barcode("5391516590013")
        assert ean13.normalized == "5391516590013"
        assert ean13.format == BarcodeFormat.EAN_13

        leading_zero_ean13 = normalize_and_validate_barcode("0012345678905")
        assert leading_zero_ean13.normalized == "0012345678905"
        assert leading_zero_ean13.format == BarcodeFormat.EAN_13
        assert "012345678905" in leading_zero_ean13.lookup_candidates

    def test_validates_ean8_and_upca_with_hyphen_stripping_and_leading_zeros(self) -> None:
        ean8 = normalize_and_validate_barcode("0012-3457")
        assert ean8.normalized == "00123457"
        assert ean8.format == BarcodeFormat.EAN_8
        assert ean8.lookup_candidates == ("00123457",)

        upca = normalize_and_validate_barcode(" 012345 678905 ")
        assert upca.normalized == "012345678905"
        assert upca.format == BarcodeFormat.UPC_A
        assert "012345678905" in upca.lookup_candidates
        assert "0012345678905" in upca.lookup_candidates

    def test_upca_and_zero_prefixed_ean13_match_canonically(self) -> None:
        assert barcodes_match("012345678905", "0012345678905") is True
        assert barcodes_match("00123457", "00123457") is True
        assert barcodes_match("5391516590013", "5391516590020") is False

    def test_rejects_gtin14_itf14_with_clear_validation_error(self) -> None:
        with pytest.raises(ValidationDomainError, match="GTIN-14"):
            normalize_and_validate_barcode("15391516590011")

    @pytest.mark.parametrize(
        "bad_barcode",
        [
            "",
            "   ",
            "5391516590015",  # wrong check digit
            "00123456",  # wrong EAN-8 check digit
            "012345678900",  # wrong UPC-A check digit
            "12345678901",  # invalid 11-digit length
            "53915ABC90014",  # non-digit chars
            "٥٣٩١٥١٦٥٩٠٠١٤",  # non-ASCII digits
        ],
    )
    def test_rejects_invalid_checksums_lengths_and_characters(self, bad_barcode: str) -> None:
        with pytest.raises(ValidationDomainError):
            normalize_and_validate_barcode(bad_barcode)


class TestIrishMarketRelevanceClassification:
    def test_explicit_ireland_tag_classifies_as_irish_market(self) -> None:
        relevance = classify_irish_market_relevance(["en:united-kingdom", "en:ireland"])
        assert relevance == MarketRelevance.IRISH_MARKET

    def test_uk_tag_without_ireland_classifies_as_uk_and_common_market(self) -> None:
        relevance = classify_irish_market_relevance(["en:united-kingdom", "en:france"])
        assert relevance == MarketRelevance.UK_AND_COMMON_MARKET

    def test_non_irish_known_and_unknown_countries(self) -> None:
        assert classify_irish_market_relevance(["en:france"]) == MarketRelevance.NON_IRISH_KNOWN
        assert classify_irish_market_relevance([]) == MarketRelevance.UNKNOWN

    def test_never_infers_irish_relevance_from_539_barcode_prefix(self) -> None:
        normalized = normalize_openfoodfacts_product(
            raw_product={
                "code": "5391516590013",
                "product_name": "Kerrygold Pure Irish Butter 250g",
                "brands": "Kerrygold",
                "countries_tags": [],
                "origins_tags": ["en:ireland"],
                "manufacturing_places": "Cork, Ireland",
            },
            requested_barcode="5391516590013",
            allow_external_images=False,
        )
        assert normalized.market_relevance == MarketRelevance.UNKNOWN
        assert normalized.sales_markets_tags == []
        assert normalized.product_origin_tags == ["en:ireland"]
        assert normalized.manufacturing_places_raw == "Cork, Ireland"

    def test_distinguishes_sales_market_from_product_origin(self) -> None:
        normalized = normalize_openfoodfacts_product(
            raw_product={
                "code": "5391516590013",
                "product_name": "Irish Cheddar Cheese",
                "countries_tags": ["en:france"],
                "countries": "France",
                "origins_tags": ["en:ireland"],
                "manufacturing_places": "Ireland",
            },
            requested_barcode="5391516590013",
            allow_external_images=False,
        )
        assert normalized.market_relevance == MarketRelevance.NON_IRISH_KNOWN
        assert normalized.sales_markets_tags == ["en:france"]
        assert normalized.source_countries_raw == "France"
        assert normalized.product_origin_tags == ["en:ireland"]


class TestNormalizationValidationAndDiffs:
    def test_normalizes_full_product_nutrition_allergens_and_odbl_attribution(self) -> None:
        normalized = normalize_openfoodfacts_product(
            raw_product={
                "code": "5391516590013",
                "product_name_en": "Organic Whole Milk 1L",
                "brands": "Glenisk, Organic Dairy",
                "generic_name_en": "Irish organic whole pasteurised cow's milk.",
                "ingredients_text_en": "Organic whole pasteurised cow's milk.",
                "allergens_tags": ["en:milk", "en:milk", "fr:lait"],
                "labels_tags": ["en:organic", "en:vegetarian", "en:green-dot"],
                "countries_tags": ["en:ireland"],
                "countries": "Ireland",
                "origins_tags": ["en:ireland"],
                "serving_size": "200 ml",
                "nutriments": {
                    "energy-kj_100g": 272,
                    "energy-kcal_100g": 65,
                    "fat_100g": 3.6,
                    "saturated-fat_100g": 2.3,
                    "carbohydrates_100g": 4.7,
                    "sugars_100g": 4.7,
                    "fiber_100g": 0,
                    "proteins_100g": 3.4,
                    "salt_100g": 0.1,
                    "sodium_100g": 0.04,
                    "sodium_unit": "g",
                },
                "image_front_url": "https://images.openfoodfacts.org/images/products/539/151/659/0014/front_en.1.400.jpg",
                "image_license": "cc-by-sa-3.0",
                "image_attribution": "Open Food Facts contributor @irishshopper",
            },
            requested_barcode="5391516590013",
            allow_external_images=False,
        )

        assert normalized.database_license == OFF_DATABASE_LICENSE
        assert normalized.market_relevance == MarketRelevance.IRISH_MARKET
        assert normalized.name == "Organic Whole Milk 1L"
        assert normalized.brand == "Glenisk"
        assert normalized.allergens == ["Milk"]
        assert normalized.dietary_tags == ["Organic", "Vegetarian"]
        assert normalized.nutrition_info is not None
        assert normalized.nutrition_info["per_100"]["fat_g"] == "3.6"
        assert normalized.nutrition_info["source_units"]["sodium"] == "g"

        internal = InternalProductSnapshot(
            name="Old Name",
            brand=None,
            description=None,
            ingredients_text=None,
            allergens=[],
            dietary_tags=[],
            nutrition_info=None,
            image_media_id=None,
            image_url=None,
        )
        diffs = build_enrichment_field_diffs(normalized, internal)
        by_field = {item.field_name: item for item in diffs}

        assert (
            by_field[EnrichableFieldName.NAME].validation_status
            == EnrichmentFieldValidationStatus.VALID
        )
        assert (
            by_field[EnrichableFieldName.NAME].review_status == EnrichmentFieldReviewStatus.PENDING
        )
        assert by_field[EnrichableFieldName.NAME].existing_value == "Old Name"
        assert by_field[EnrichableFieldName.NAME].proposed_value == "Organic Whole Milk 1L"

        # Default CATALOGUE_ENRICHMENT_ALLOW_EXTERNAL_IMAGES=false keeps external images UNAVAILABLE
        assert by_field[EnrichableFieldName.IMAGE].validation_status == (
            EnrichmentFieldValidationStatus.UNAVAILABLE
        )
        assert by_field[EnrichableFieldName.IMAGE].review_status == (
            EnrichmentFieldReviewStatus.INVALID
        )
        # Never stages pricing/stock/VAT/DRS fields
        assert set(by_field.keys()) == set(EnrichableFieldName)

    def test_enables_image_staging_only_when_allowed_and_licensed_on_allowlisted_host(self) -> None:
        raw = {
            "code": "5391516590013",
            "product_name": "Test Bar",
            "image_front_url": "https://images.openfoodfacts.org/images/products/539/151/659/0014/front.jpg",
            "image_license": "CC-BY-SA-3.0",
            "image_attribution": "Photo by contributor Alice (CC BY-SA 3.0)",
        }
        internal = InternalProductSnapshot(
            name="Test Bar",
            brand=None,
            description=None,
            ingredients_text=None,
            allergens=[],
            dietary_tags=[],
            nutrition_info=None,
            image_media_id=None,
            image_url=None,
        )

        licensed = normalize_openfoodfacts_product(
            raw_product=raw,
            requested_barcode="5391516590013",
            allow_external_images=True,
        )
        diffs_ok = {d.field_name: d for d in build_enrichment_field_diffs(licensed, internal)}
        assert diffs_ok[EnrichableFieldName.IMAGE].validation_status == (
            EnrichmentFieldValidationStatus.VALID
        )
        assert diffs_ok[EnrichableFieldName.IMAGE].review_status == (
            EnrichmentFieldReviewStatus.PENDING
        )

        # Missing attribution -> UNAVAILABLE
        no_attr = normalize_openfoodfacts_product(
            raw_product={**raw, "image_attribution": ""},
            requested_barcode="5391516590013",
            allow_external_images=True,
        )
        diffs_no_attr = {d.field_name: d for d in build_enrichment_field_diffs(no_attr, internal)}
        assert diffs_no_attr[EnrichableFieldName.IMAGE].validation_status == (
            EnrichmentFieldValidationStatus.UNAVAILABLE
        )
        assert diffs_no_attr[EnrichableFieldName.IMAGE].review_status == (
            EnrichmentFieldReviewStatus.INVALID
        )

        # Untrusted host -> UNAVAILABLE
        bad_host = normalize_openfoodfacts_product(
            raw_product={**raw, "image_front_url": "https://cdn.untrusted.invalid/bar.jpg"},
            requested_barcode="5391516590013",
            allow_external_images=True,
        )
        diffs_bad_host = {d.field_name: d for d in build_enrichment_field_diffs(bad_host, internal)}
        assert diffs_bad_host[EnrichableFieldName.IMAGE].validation_status == (
            EnrichmentFieldValidationStatus.UNAVAILABLE
        )

    def test_marks_invalid_nutrition_and_overlong_fields_invalid_and_missing_safe(self) -> None:
        normalized = normalize_openfoodfacts_product(
            raw_product={
                "code": "5391516590013",
                "product_name": "X" * 205,  # exceeds 200 char limit
                "brands": "",
                "nutriments": {
                    "energy-kcal_100g": -10,
                    "sugars_100g": 125.5,
                },
            },
            requested_barcode="5391516590013",
            allow_external_images=False,
        )
        internal = InternalProductSnapshot(
            name="Valid Existing Name",
            brand="Existing Brand",
            description="Existing Description",
            ingredients_text="Oats, Water",
            allergens=["Gluten"],
            dietary_tags=[],
            nutrition_info={"per_100": {"energy_kcal": "120"}},
            image_media_id=None,
            image_url=None,
        )
        diffs = {d.field_name: d for d in build_enrichment_field_diffs(normalized, internal)}

        assert diffs[EnrichableFieldName.NAME].validation_status == (
            EnrichmentFieldValidationStatus.INVALID
        )
        assert diffs[EnrichableFieldName.NAME].review_status == (
            EnrichmentFieldReviewStatus.INVALID
        )
        assert diffs[EnrichableFieldName.NUTRITION_INFO].validation_status == (
            EnrichmentFieldValidationStatus.INVALID
        )
        assert diffs[EnrichableFieldName.BRAND].validation_status == (
            EnrichmentFieldValidationStatus.MISSING
        )
        assert diffs[EnrichableFieldName.BRAND].proposed_value is None
        assert diffs[EnrichableFieldName.BRAND].review_status == (
            EnrichmentFieldReviewStatus.INVALID
        )


class TestOpenFoodFactsProvider:
    @pytest.mark.asyncio
    async def test_fetches_parses_and_minimizes_raw_snapshot_without_pii(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path.endswith("/api/v2/product/5391516590013.json")
            assert "GroceryStorePlatform" in request.headers.get("User-Agent", "")
            return httpx.Response(
                200,
                json={
                    "status": 1,
                    "code": "5391516590013",
                    "product": {
                        "code": "5391516590013",
                        "product_name": "Barry's Tea Gold Blend 80s",
                        "brands": "Barry's Tea",
                        "countries_tags": ["en:ireland"],
                        "creator": "some_personal_username",
                        "last_editor_email": "private@example.com",
                        "editors_tags": ["user1", "user2"],
                    },
                },
            )

        provider = OpenFoodFactsProvider(
            base_url="https://world.openfoodfacts.org",
            user_agent="GroceryStorePlatform/1.0 (+https://example.ie)",
            client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
            rate_limiter=InMemorySlidingWindowRateLimiter(max_requests=10, window_seconds=60),
        )
        result = await provider.fetch_by_barcode("5391516590013")
        assert result.outcome == ProviderLookupOutcome.FOUND
        assert result.product is not None
        assert result.product.name == "Barry's Tea Gold Blend 80s"
        assert result.sanitized_raw_snapshot is not None
        assert "creator" not in result.sanitized_raw_snapshot
        assert "last_editor_email" not in result.sanitized_raw_snapshot
        assert "editors_tags" not in result.sanitized_raw_snapshot

    @pytest.mark.asyncio
    async def test_returns_not_found_on_404_or_status_zero(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            if "00123457" in str(request.url):
                return httpx.Response(200, json={"status": 0, "code": "00123457"})
            return httpx.Response(404, json={"status": 0})

        provider = OpenFoodFactsProvider(
            base_url="https://world.openfoodfacts.org",
            user_agent="GroceryStorePlatform/1.0",
            client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )
        res_404 = await provider.fetch_by_barcode("5391516590013")
        res_zero = await provider.fetch_by_barcode("00123457")
        assert res_404.outcome == ProviderLookupOutcome.NOT_FOUND
        assert res_zero.outcome == ProviderLookupOutcome.NOT_FOUND

    @pytest.mark.asyncio
    async def test_retries_transient_5xx_and_429_with_backoff_then_succeeds(self) -> None:
        attempts = 0
        sleeps: list[float] = []

        async def fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        async def handler(_request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return httpx.Response(429, headers={"Retry-After": "1"})
            if attempts == 2:
                return httpx.Response(503)
            return httpx.Response(
                200,
                json={
                    "status": 1,
                    "product": {
                        "code": "5391516590013",
                        "product_name": "Recovered Product",
                        "countries_tags": ["en:ireland"],
                    },
                },
            )

        provider = OpenFoodFactsProvider(
            base_url="https://world.openfoodfacts.org",
            user_agent="GroceryStorePlatform/1.0",
            client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
            max_retries=2,
            base_backoff_seconds=0.25,
            sleep_fn=fake_sleep,
        )
        result = await provider.fetch_by_barcode("5391516590013")
        assert result.outcome == ProviderLookupOutcome.FOUND
        assert attempts == 3
        assert len(sleeps) == 2
        assert sleeps[0] >= 1.0  # honored Retry-After

    @pytest.mark.asyncio
    async def test_rejects_oversized_payload_and_malformed_json(self) -> None:
        async def oversized_handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=b"{" + b"a" * 2048 + b"}")

        provider = OpenFoodFactsProvider(
            base_url="https://world.openfoodfacts.org",
            user_agent="GroceryStorePlatform/1.0",
            client=httpx.AsyncClient(transport=httpx.MockTransport(oversized_handler)),
            max_response_bytes=512,
        )
        with pytest.raises(ExternalServiceUnavailableError, match="size"):
            await provider.fetch_by_barcode("5391516590013")

        async def bad_json_handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=b"{not-valid-json")

        provider_bad = OpenFoodFactsProvider(
            base_url="https://world.openfoodfacts.org",
            user_agent="GroceryStorePlatform/1.0",
            client=httpx.AsyncClient(transport=httpx.MockTransport(bad_json_handler)),
        )
        with pytest.raises(ExternalServiceUnavailableError):
            await provider_bad.fetch_by_barcode("5391516590013")

    @pytest.mark.asyncio
    async def test_distributed_rate_limiter_blocks_before_upstream_http_call(self) -> None:
        http_calls = 0

        async def handler(_request: httpx.Request) -> httpx.Response:
            nonlocal http_calls
            http_calls += 1
            return httpx.Response(200, json={"status": 0})

        limiter = InMemorySlidingWindowRateLimiter(max_requests=1, window_seconds=60)
        provider = OpenFoodFactsProvider(
            base_url="https://world.openfoodfacts.org",
            user_agent="GroceryStorePlatform/1.0",
            client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
            rate_limiter=limiter,
        )
        await provider.fetch_by_barcode("5391516590013", actor_key="admin:1")
        assert http_calls == 1

        with pytest.raises(RateLimitExceededError):
            await provider.fetch_by_barcode("5391516590013", actor_key="admin:1")
        assert http_calls == 1

    @pytest.mark.asyncio
    async def test_timeouts_retry_and_raise_service_unavailable_when_exhausted(self) -> None:
        attempts = 0
        sleeps: list[float] = []

        async def fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        async def timeout_handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            raise httpx.ReadTimeout("timed out", request=request)

        provider = OpenFoodFactsProvider(
            base_url="https://world.openfoodfacts.org",
            user_agent="GroceryStorePlatform/1.0",
            client=httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler)),
            max_retries=2,
            base_backoff_seconds=0.1,
            sleep_fn=fake_sleep,
        )
        with pytest.raises(ExternalServiceUnavailableError, match="timed out"):
            await provider.fetch_by_barcode("5391516590013")
        assert attempts == 3
        assert sleeps == [0.1, 0.2]

    def test_nutrition_preserves_original_units_during_mg_conversion(self) -> None:
        normalized = normalize_openfoodfacts_product(
            raw_product={
                "code": "5391516590013",
                "product_name": "Sparkling Water",
                "nutrition_data_per": "100ml",
                "nutriments": {
                    "sodium_100ml": 25,
                    "sodium_unit": "mg",
                },
            },
            requested_barcode="5391516590013",
            allow_external_images=False,
        )
        assert normalized.nutrition_info is not None
        assert normalized.nutrition_info["source_basis"] == "100ml"
        assert normalized.nutrition_info["per_100"]["sodium_g"] == "0.025"
        assert normalized.nutrition_info["source_units"]["sodium"] == "mg"
        assert normalized.nutrition_info["source_values"]["sodium"] == "25"
