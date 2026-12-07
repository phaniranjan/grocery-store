"""Idempotent local development seed script (APP_ENV='local' only)."""

import argparse
import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

from app.config import Settings, get_settings
from app.core.database import create_db_engine, create_session_factory
from app.core.security import PasswordHasher, UserRole
from app.modules.auth.models import UserModel
from app.modules.catalogue.models import CategoryModel, PricingUnit, ProductModel
from app.modules.customers.models import (
    CustomerAddressModel,
    CustomerProfileModel,
    SubstitutionPreference,
)
from app.modules.inventory.models import InventoryItemModel
from app.modules.pricing_vat.models import (
    DeliveryVatMode,
    StoreSettingsModel,
    TaxCategoryModel,
    VatRoundingMode,
)
from app.modules.promotions.models import DiscountType, PromotionModel
from app.modules.slots.calculator import STORE_TIMEZONE, compute_slot_window_utc
from app.modules.slots.models import FulfilmentSlotModel, FulfilmentType
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

LOCAL_SEED_CREDENTIALS = {
    "customer_email": "customer@local.grocerystore.ie",
    "customer_password": "CustomerLocal123!",
    "picker_email": "picker@local.grocerystore.ie",
    "picker_password": "PickerLocal123!",
    "manager_email": "manager@local.grocerystore.ie",
    "manager_password": "ManagerLocal123!",
    "admin_email": "admin@local.grocerystore.ie",
    "admin_password": "AdminLocal123!",
}


@dataclass(frozen=True, slots=True)
class SeedProductSpec:
    """Declarative local seed product specification with local image path."""

    category_slug: str
    tax_code: str
    sku: str
    name: str
    slug: str
    brand: str
    description: str
    pricing_unit: PricingUnit
    unit_display_label: str
    unit_price_incl_vat: Decimal
    deposit_amount_eur: Decimal
    dietary_tags: list[str]
    image_url: str
    initial_stock: Decimal


SEED_PRODUCTS: tuple[SeedProductSpec, ...] = (
    SeedProductSpec(
        category_slug="dairy-eggs",
        tax_code="ZERO_0",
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
    ),
    SeedProductSpec(
        category_slug="dairy-eggs",
        tax_code="ZERO_0",
        sku="IE-DAIRY-002",
        name="Free-Range Large Eggs (6 Pack)",
        slug="free-range-large-eggs-6",
        brand="Boyne Valley Farms",
        description="Grade A Bord Bia quality assured free-range eggs.",
        pricing_unit=PricingUnit.UNIT,
        unit_display_label="6 pack",
        unit_price_incl_vat=Decimal("2.85"),
        deposit_amount_eur=Decimal("0.00"),
        dietary_tags=["vegetarian"],
        image_url="/images/products/free-range-large-eggs-6.webp",
        initial_stock=Decimal("50.000"),
    ),
    SeedProductSpec(
        category_slug="artisan-bakery",
        tax_code="ZERO_0",
        sku="IE-BAKE-001",
        name="Sourdough Country Loaf 800g",
        slug="sourdough-country-loaf-800g",
        brand="Ballymaloe Bakehouse",
        description="Slow-fermented stoneground sourdough loaf.",
        pricing_unit=PricingUnit.UNIT,
        unit_display_label="800g loaf",
        unit_price_incl_vat=Decimal("4.20"),
        deposit_amount_eur=Decimal("0.00"),
        dietary_tags=["vegan"],
        image_url="/images/products/sourdough-country-loaf-800g.webp",
        initial_stock=Decimal("40.000"),
    ),
    SeedProductSpec(
        category_slug="fresh-produce",
        tax_code="ZERO_0",
        sku="IE-PROD-001",
        name="Rooster Potatoes (Sold per kg)",
        slug="rooster-potatoes-kg",
        brand="Meath Harvest",
        description="Floury Irish Rooster potatoes weighed per kilogram.",
        pricing_unit=PricingUnit.KG,
        unit_display_label="per kg",
        unit_price_incl_vat=Decimal("1.90"),
        deposit_amount_eur=Decimal("0.00"),
        dietary_tags=["vegan", "gluten-free"],
        image_url="/images/products/rooster-potatoes-kg.webp",
        initial_stock=Decimal("80.000"),
    ),
    SeedProductSpec(
        category_slug="drinks-return",
        tax_code="STANDARD_23",
        sku="IE-DRINK-001",
        name="Sparkling Wicklow Spring Water 500ml",
        slug="sparkling-wicklow-spring-500ml",
        brand="Wicklow Springs",
        description="Includes €0.15 Re-turn Deposit Return Scheme bottle fee (0% VAT).",
        pricing_unit=PricingUnit.UNIT,
        unit_display_label="500ml bottle",
        unit_price_incl_vat=Decimal("1.50"),
        deposit_amount_eur=Decimal("0.15"),
        dietary_tags=["vegan", "gluten-free"],
        image_url="/images/products/sparkling-wicklow-spring-500ml.webp",
        initial_stock=Decimal("100.000"),
    ),
    SeedProductSpec(
        category_slug="drinks-return",
        tax_code="STANDARD_23",
        sku="IE-DRINK-002",
        name="Craft Ginger Beer 4x330ml Cans",
        slug="craft-ginger-beer-4pack",
        brand="Dublin Brew Co",
        description="Non-alcoholic craft ginger beer including 4x €0.15 DRS deposit.",
        pricing_unit=PricingUnit.UNIT,
        unit_display_label="4 x 330ml pack",
        unit_price_incl_vat=Decimal("6.40"),
        deposit_amount_eur=Decimal("0.60"),
        dietary_tags=["vegan"],
        image_url="/images/products/craft-ginger-beer-4pack.webp",
        initial_stock=Decimal("45.000"),
    ),
)


async def _upsert_tax_category(
    session: AsyncSession,
    *,
    code: str,
    name: str,
    rate: Decimal,
) -> TaxCategoryModel:
    stmt = (
        pg_insert(TaxCategoryModel)
        .values(id=uuid4(), code=code, name=name, rate=rate, is_active=True)
        .on_conflict_do_nothing(index_elements=["code"])
    )
    await session.execute(stmt)
    row = await session.scalar(select(TaxCategoryModel).where(TaxCategoryModel.code == code))
    assert row is not None
    return row


async def _upsert_category(
    session: AsyncSession,
    *,
    name: str,
    slug: str,
    sort_order: int,
    refresh_catalogue: bool = False,
) -> CategoryModel:
    insert_stmt = pg_insert(CategoryModel).values(
        id=uuid4(), name=name, slug=slug, sort_order=sort_order, is_active=True
    )
    stmt = (
        insert_stmt.on_conflict_do_update(
            index_elements=["slug"],
            set_={"name": name, "sort_order": sort_order, "is_active": True},
        )
        if refresh_catalogue
        else insert_stmt.on_conflict_do_nothing(index_elements=["slug"])
    )
    await session.execute(stmt)
    row = await session.scalar(select(CategoryModel).where(CategoryModel.slug == slug))
    assert row is not None
    return row


async def _upsert_product_and_inventory(
    session: AsyncSession,
    *,
    category_id: Any,
    tax_category_id: Any,
    sku: str,
    name: str,
    slug: str,
    brand: str,
    description: str,
    pricing_unit: PricingUnit,
    unit_display_label: str,
    unit_price_incl_vat: Decimal,
    deposit_amount_eur: Decimal,
    dietary_tags: list[str],
    image_url: str | None = None,
    initial_stock: Decimal,
    now: datetime,
    refresh_catalogue: bool = False,
) -> None:
    insert_stmt = pg_insert(ProductModel).values(
        id=uuid4(),
        category_id=category_id,
        tax_category_id=tax_category_id,
        sku=sku,
        name=name,
        slug=slug,
        brand=brand,
        description=description,
        pricing_unit=pricing_unit.value,
        unit_display_label=unit_display_label,
        unit_price_incl_vat=unit_price_incl_vat,
        deposit_amount_eur=deposit_amount_eur,
        allergens=[],
        dietary_tags=dietary_tags,
        image_url=image_url,
        is_age_restricted=False,
        is_active=True,
    )
    preserved_or_backfilled_image = func.coalesce(
        func.nullif(ProductModel.image_url, ""), image_url
    )
    if refresh_catalogue:
        stmt = insert_stmt.on_conflict_do_update(
            index_elements=["sku"],
            set_={
                "category_id": category_id,
                "tax_category_id": tax_category_id,
                "name": name,
                "brand": brand,
                "description": description,
                "pricing_unit": pricing_unit.value,
                "unit_display_label": unit_display_label,
                "unit_price_incl_vat": unit_price_incl_vat,
                "deposit_amount_eur": deposit_amount_eur,
                "dietary_tags": dietary_tags,
                "image_url": preserved_or_backfilled_image,
                "is_active": True,
                "updated_at": now,
            },
        )
    elif image_url is not None:
        # Backfill NULL/blank image_url for already-seeded rows without overwriting admin edits.
        stmt = insert_stmt.on_conflict_do_update(
            index_elements=["sku"],
            set_={
                "image_url": preserved_or_backfilled_image,
                "updated_at": now,
            },
            where=or_(ProductModel.image_url.is_(None), ProductModel.image_url == ""),
        )
    else:
        stmt = insert_stmt.on_conflict_do_nothing(index_elements=["sku"])
    await session.execute(stmt)
    product = await session.scalar(select(ProductModel).where(ProductModel.sku == sku))
    assert product is not None

    inv_stmt = (
        pg_insert(InventoryItemModel)
        .values(
            product_id=product.id,
            on_hand_qty=initial_stock,
            reserved_qty=Decimal("0.000"),
            low_stock_threshold=Decimal("5.000"),
            version=1,
            updated_at=now,
        )
        .on_conflict_do_nothing(index_elements=["product_id"])
    )
    await session.execute(inv_stmt)


def compute_rolling_slot_dates(now: datetime, *, days: int = 7) -> list[date]:
    """Return `days` consecutive calendar dates starting with today in Europe/Dublin."""
    if days <= 0:
        return []
    utc_now = now if now.tzinfo is not None else now.replace(tzinfo=UTC)
    dublin_today = utc_now.astimezone(STORE_TIMEZONE).date()
    return [dublin_today + timedelta(days=offset) for offset in range(days)]


async def seed_local_database(
    settings: Settings,
    *,
    refresh_catalogue: bool = False,
) -> dict[str, Any]:
    """Seed an idempotent Irish grocery catalogue, slots, and users for local dev only."""
    if settings.app_env != "local":
        raise ValueError("Local dev seed script can only run when APP_ENV='local'.")

    now = datetime.now(UTC)
    hasher = PasswordHasher()
    engine = create_db_engine(settings)
    session_factory = create_session_factory(engine)

    try:
        async with session_factory() as session:
            # 1. Store settings & Irish VAT categories (never overwrite existing config)
            zero_tax = await _upsert_tax_category(
                session, code="ZERO_0", name="Zero Rate (0%)", rate=Decimal("0.0000")
            )
            _reduced_tax = await _upsert_tax_category(
                session, code="REDUCED_9", name="Reduced Rate (9%)", rate=Decimal("0.0900")
            )
            std_tax = await _upsert_tax_category(
                session, code="STANDARD_23", name="Standard Rate (23%)", rate=Decimal("0.2300")
            )

            settings_stmt = (
                pg_insert(StoreSettingsModel)
                .values(
                    id=1,
                    store_name="Emerald Isle Grocers",
                    min_order_eur=Decimal("15.00"),
                    delivery_fee_eur=Decimal("4.50"),
                    free_delivery_threshold_eur=Decimal("50.00"),
                    collection_fee_eur=Decimal("0.00"),
                    delivery_vat_mode=DeliveryVatMode.STANDARD_23.value,
                    vat_rounding_mode=VatRoundingMode.LINE_LEVEL.value,
                    tax_config_confirmed=True,
                    tax_confirmed_at=now,
                    allowed_eircode_prefixes=["D01", "D02", "D04", "D06", "D08"],
                    updated_at=now,
                )
                .on_conflict_do_nothing(index_elements=["id"])
            )
            await session.execute(settings_stmt)

            # 2. Sample Picker Staff, Store Manager, Admin, and Customer with saved Dublin address
            for email, password, role in (
                (
                    LOCAL_SEED_CREDENTIALS["picker_email"],
                    LOCAL_SEED_CREDENTIALS["picker_password"],
                    UserRole.PICKER_STAFF.value,
                ),
                (
                    LOCAL_SEED_CREDENTIALS["manager_email"],
                    LOCAL_SEED_CREDENTIALS["manager_password"],
                    UserRole.STORE_MANAGER.value,
                ),
                (
                    LOCAL_SEED_CREDENTIALS["admin_email"],
                    LOCAL_SEED_CREDENTIALS["admin_password"],
                    UserRole.ADMIN.value,
                ),
                (
                    LOCAL_SEED_CREDENTIALS["customer_email"],
                    LOCAL_SEED_CREDENTIALS["customer_password"],
                    UserRole.CUSTOMER.value,
                ),
            ):
                user_stmt = (
                    pg_insert(UserModel)
                    .values(
                        id=uuid4(),
                        email=email,
                        password_hash=hasher.hash_password(password),
                        role=role,
                        is_active=True,
                    )
                    .on_conflict_do_nothing(index_elements=["email"])
                )
                await session.execute(user_stmt)

            cust_user = await session.scalar(
                select(UserModel).where(UserModel.email == LOCAL_SEED_CREDENTIALS["customer_email"])
            )
            assert cust_user is not None

            prof_stmt = (
                pg_insert(CustomerProfileModel)
                .values(
                    id=uuid4(),
                    user_id=cust_user.id,
                    first_name="Aoife",
                    last_name="Murphy",
                    phone="+353871234567",
                    default_substitution_pref=SubstitutionPreference.ALLOW_SIMILAR.value,
                    marketing_opt_in=False,
                )
                .on_conflict_do_nothing(index_elements=["user_id"])
            )
            await session.execute(prof_stmt)
            cust_profile = await session.scalar(
                select(CustomerProfileModel).where(CustomerProfileModel.user_id == cust_user.id)
            )
            assert cust_profile is not None

            existing_addr = await session.scalar(
                select(CustomerAddressModel).where(
                    CustomerAddressModel.customer_id == cust_profile.id
                )
            )
            if existing_addr is None:
                session.add(
                    CustomerAddressModel(
                        id=uuid4(),
                        customer_id=cust_profile.id,
                        label="Home (Dublin 2)",
                        line_1="12 Grafton Street",
                        line_2="Apt 4",
                        city="Dublin 2",
                        county="Dublin",
                        eircode="D02 X285",
                        delivery_notes="Ring apartment 4 buzzer on arrival.",
                        is_default=True,
                    )
                )

            # 3. Categories, Products, Inventory
            dairy = await _upsert_category(
                session,
                name="Dairy & Eggs",
                slug="dairy-eggs",
                sort_order=1,
                refresh_catalogue=refresh_catalogue,
            )
            produce = await _upsert_category(
                session,
                name="Fresh Produce",
                slug="fresh-produce",
                sort_order=2,
                refresh_catalogue=refresh_catalogue,
            )
            drinks = await _upsert_category(
                session,
                name="Drinks & Re-turn",
                slug="drinks-return",
                sort_order=3,
                refresh_catalogue=refresh_catalogue,
            )
            bakery = await _upsert_category(
                session,
                name="Artisan Bakery",
                slug="artisan-bakery",
                sort_order=4,
                refresh_catalogue=refresh_catalogue,
            )

            category_ids_by_slug = {
                "dairy-eggs": dairy.id,
                "fresh-produce": produce.id,
                "drinks-return": drinks.id,
                "artisan-bakery": bakery.id,
            }
            tax_ids_by_code = {
                "ZERO_0": zero_tax.id,
                "STANDARD_23": std_tax.id,
            }

            for spec in SEED_PRODUCTS:
                await _upsert_product_and_inventory(
                    session,
                    category_id=category_ids_by_slug[spec.category_slug],
                    tax_category_id=tax_ids_by_code[spec.tax_code],
                    sku=spec.sku,
                    name=spec.name,
                    slug=spec.slug,
                    brand=spec.brand,
                    description=spec.description,
                    pricing_unit=spec.pricing_unit,
                    unit_display_label=spec.unit_display_label,
                    unit_price_incl_vat=spec.unit_price_incl_vat,
                    deposit_amount_eur=spec.deposit_amount_eur,
                    dietary_tags=spec.dietary_tags,
                    image_url=spec.image_url,
                    initial_stock=spec.initial_stock,
                    now=now,
                    refresh_catalogue=refresh_catalogue,
                )

            # 4. Promotions
            for code, dtype, val, min_ord, max_disc in (
                (
                    "WELCOME5",
                    DiscountType.FIXED_AMOUNT.value,
                    Decimal("5.00"),
                    Decimal("20.00"),
                    None,
                ),
                (
                    "FRESH10",
                    DiscountType.PERCENTAGE.value,
                    Decimal("10.00"),
                    Decimal("10.00"),
                    Decimal("15.00"),
                ),
            ):
                promo_stmt = (
                    pg_insert(PromotionModel)
                    .values(
                        id=uuid4(),
                        code=code,
                        discount_type=dtype,
                        discount_value=val,
                        min_order_eur=min_ord,
                        max_discount_eur=max_disc,
                        max_total_uses=1000,
                        max_uses_per_customer=5,
                        current_uses=0,
                        starts_at=now - timedelta(days=1),
                        ends_at=now + timedelta(days=90),
                        is_active=True,
                    )
                    .on_conflict_do_nothing(index_elements=["code"])
                )
                await session.execute(promo_stmt)

            # 5. Rolling Delivery and Collection slots for today + next 6 days (Europe/Dublin)
            slot_dates = compute_rolling_slot_dates(now)
            slot_count = 0
            for slot_day in slot_dates:
                for hour_start, hour_end in ((9, 11), (14, 16), (18, 20)):
                    for slot_type in (FulfilmentType.DELIVERY, FulfilmentType.COLLECTION):
                        starts_utc, ends_utc, cutoff_utc = compute_slot_window_utc(
                            slot_date=slot_day,
                            start_time=time(hour_start, 0),
                            end_time=time(hour_end, 0),
                            cutoff_minutes_before=120,
                        )
                        slot_stmt = (
                            pg_insert(FulfilmentSlotModel)
                            .values(
                                id=uuid4(),
                                slot_type=slot_type.value,
                                slot_date=slot_day,
                                starts_at=starts_utc,
                                ends_at=ends_utc,
                                cutoff_at=cutoff_utc,
                                max_orders=12,
                                reserved_count=0,
                                is_blocked=False,
                            )
                            .on_conflict_do_nothing(index_elements=["slot_type", "starts_at"])
                        )
                        await session.execute(slot_stmt)
                        slot_count += 1

            await session.commit()
            return {
                "products_seeded": len(SEED_PRODUCTS),
                "slots_ensured": slot_count,
                "catalogue_refreshed": refresh_catalogue,
                "customer_email": LOCAL_SEED_CREDENTIALS["customer_email"],
                "manager_email": LOCAL_SEED_CREDENTIALS["manager_email"],
            }
    finally:
        await engine.dispose()


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Non-destructive local dev seed utility")
    parser.add_argument(
        "--refresh-catalogue",
        action="store_true",
        help=(
            "Explicitly update seeded category and product catalog fields while still "
            "preserving store settings, tax settings, and inventory."
        ),
    )
    args = parser.parse_args(argv)
    settings = get_settings()
    summary = asyncio.run(seed_local_database(settings, refresh_catalogue=args.refresh_catalogue))
    print(f"Seeded local database: {summary}")


if __name__ == "__main__":
    main()
