from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from app.config import Settings
from app.modules.catalogue.models import PricingUnit
from scripts.seed_local_dev import (
    SEED_PRODUCTS,
    _upsert_product_and_inventory,
    main,
    seed_local_database,
)
from sqlalchemy.dialects import postgresql


class _FakeProductRow:
    def __init__(self) -> None:
        self.id = uuid4()


class _CaptureSession:
    """Minimal AsyncSession stub capturing compiled SQL statements for seed upsert tests."""

    def __init__(self) -> None:
        self.executed: list[object] = []

    async def execute(self, stmt: object) -> None:
        self.executed.append(stmt)

    async def scalar(self, stmt: object) -> _FakeProductRow:
        _ = stmt
        return _FakeProductRow()


@pytest.mark.unit
@pytest.mark.parametrize("bad_env", ["test", "staging", "production"])
async def test_seed_local_database_rejects_non_local_environment(bad_env: str) -> None:
    kwargs: dict[str, object] = {"app_env": bad_env}
    if bad_env == "production":
        kwargs.update(
            {
                "app_debug": False,
                "database_url": "postgresql+asyncpg://prod_api:StrongProdSecret99@rds.eu-west-1.internal:5432/grocery_prod",
                "jwt_secret_key": "prod-only-cryptographically-random-secret-key-64bytes",
                "outbox_encryption_key": "prod-only-outbox-encryption-secret-key-64bytes",
            }
        )
    settings = Settings(**kwargs)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="APP_ENV='local'"):
        await seed_local_database(settings)


@pytest.mark.unit
def test_seed_local_dev_cli_parses_refresh_catalogue_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[bool] = []

    async def _fake_seed(settings: Settings, *, refresh_catalogue: bool = False) -> dict[str, int]:
        _ = settings
        captured.append(refresh_catalogue)
        return {"products_seeded": 6}

    monkeypatch.setattr("scripts.seed_local_dev.get_settings", lambda: Settings(app_env="local"))
    monkeypatch.setattr("scripts.seed_local_dev.seed_local_database", _fake_seed)

    main([])
    main(["--refresh-catalogue"])
    assert captured == [False, True]


@pytest.mark.unit
def test_seed_products_define_distinct_local_webp_assets_that_exist_on_disk() -> None:
    assert len(SEED_PRODUCTS) == 6
    web_public = Path(__file__).resolve().parents[3] / "web" / "public"
    seen_urls: set[str] = set()

    for item in SEED_PRODUCTS:
        assert item.image_url.startswith("/images/products/")
        assert item.image_url.endswith(".webp")
        assert item.slug in item.image_url
        assert item.image_url not in seen_urls
        seen_urls.add(item.image_url)

        asset_path = web_public / item.image_url.lstrip("/")
        assert asset_path.is_file(), f"Missing seeded WebP asset: {asset_path}"
        assert asset_path.stat().st_size > 0


@pytest.mark.unit
@pytest.mark.parametrize("refresh_catalogue", [False, True])
async def test_upsert_product_preserves_custom_image_and_backfills_null(
    refresh_catalogue: bool,
) -> None:
    session = _CaptureSession()
    now = datetime.now(UTC)
    await _upsert_product_and_inventory(
        session,  # type: ignore[arg-type]
        category_id=uuid4(),
        tax_category_id=uuid4(),
        sku="IE-DAIRY-001",
        name="Organic Irish Whole Milk 2L",
        slug="organic-irish-whole-milk-2l",
        brand="Clonakilty Creamery",
        description="Fresh pasture-fed Irish whole milk.",
        pricing_unit=PricingUnit.UNIT,
        unit_display_label="2L carton",
        unit_price_incl_vat=Decimal("2.45"),
        deposit_amount_eur=Decimal("0.00"),
        dietary_tags=["organic", "vegetarian"],
        image_url="/images/products/organic-irish-whole-milk-2l.webp",
        initial_stock=Decimal("60.000"),
        now=now,
        refresh_catalogue=refresh_catalogue,
    )

    assert len(session.executed) == 2
    product_sql = str(
        session.executed[0].compile(  # type: ignore[attr-defined]
            dialect=postgresql.dialect()  # type: ignore[no-untyped-call]
        )
    )
    assert "ON CONFLICT (sku) DO UPDATE SET" in product_sql
    assert "coalesce(" in product_sql.lower()
    if not refresh_catalogue:
        assert "WHERE products.image_url IS NULL" in product_sql
        assert "description =" not in product_sql
    else:
        assert "description =" in product_sql


@pytest.mark.unit
def test_compute_rolling_slot_dates_uses_dublin_today_and_seven_day_window() -> None:
    from datetime import date

    from scripts.seed_local_dev import compute_rolling_slot_dates

    # 2026-07-10 23:30 UTC is 2026-07-11 00:30 IST (Europe/Dublin)
    utc_late_night = datetime(2026, 7, 10, 23, 30, tzinfo=UTC)
    dates = compute_rolling_slot_dates(utc_late_night)
    assert len(dates) == 7
    assert dates[0] == date(2026, 7, 11)
    assert dates[-1] == date(2026, 7, 17)


@pytest.mark.unit
def test_local_seed_credentials_include_all_portal_and_customer_roles() -> None:
    from scripts.seed_local_dev import LOCAL_SEED_CREDENTIALS

    for key in (
        "customer_email",
        "customer_password",
        "picker_email",
        "picker_password",
        "manager_email",
        "manager_password",
        "admin_email",
        "admin_password",
    ):
        assert key in LOCAL_SEED_CREDENTIALS
        assert isinstance(LOCAL_SEED_CREDENTIALS[key], str)
        assert len(LOCAL_SEED_CREDENTIALS[key]) >= 10
