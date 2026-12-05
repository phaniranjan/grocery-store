"""Idempotent local development seed script (APP_ENV='local' only)."""

import argparse
import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, time, timedelta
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
from app.modules.slots.calculator import compute_slot_window_utc
from app.modules.slots.models import FulfilmentSlotModel, FulfilmentType
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

LOCAL_SEED_CREDENTIALS = {
    "customer_email": "customer@local.grocerystore.ie",
    "customer_password": "CustomerLocal123!",
    "manager_email": "manager@local.grocerystore.ie",
    "manager_password": "ManagerLocal123!",
}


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
        is_age_restricted=False,
        is_active=True,
    )
    stmt = (
        insert_stmt.on_conflict_do_update(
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
                "is_active": True,
                "updated_at": now,
            },
        )
        if refresh_catalogue
        else insert_stmt.on_conflict_do_nothing(index_elements=["sku"])
    )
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

            # 2. Sample Store Manager and Customer with saved Dublin address
            for email, password, role in (
                (
                    LOCAL_SEED_CREDENTIALS["manager_email"],
                    LOCAL_SEED_CREDENTIALS["manager_password"],
                    UserRole.STORE_MANAGER.value,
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

            products = [
                (
                    dairy.id,
                    zero_tax.id,
                    "IE-DAIRY-001",
                    "Organic Irish Whole Milk 2L",
                    "organic-irish-whole-milk-2l",
                    "Clonakilty Creamery",
                    "Fresh pasture-fed Irish whole milk.",
                    PricingUnit.UNIT,
                    "2L carton",
                    Decimal("2.45"),
                    Decimal("0.00"),
                    ["organic", "vegetarian"],
                    Decimal("60.000"),
                ),
                (
                    dairy.id,
                    zero_tax.id,
                    "IE-DAIRY-002",
                    "Free-Range Large Eggs (6 Pack)",
                    "free-range-large-eggs-6",
                    "Boyne Valley Farms",
                    "Grade A Bord Bia quality assured free-range eggs.",
                    PricingUnit.UNIT,
                    "6 pack",
                    Decimal("2.85"),
                    Decimal("0.00"),
                    ["vegetarian"],
                    Decimal("50.000"),
                ),
                (
                    bakery.id,
                    zero_tax.id,
                    "IE-BAKE-001",
                    "Sourdough Country Loaf 800g",
                    "sourdough-country-loaf-800g",
                    "Ballymaloe Bakehouse",
                    "Slow-fermented stoneground sourdough loaf.",
                    PricingUnit.UNIT,
                    "800g loaf",
                    Decimal("4.20"),
                    Decimal("0.00"),
                    ["vegan"],
                    Decimal("40.000"),
                ),
                (
                    produce.id,
                    zero_tax.id,
                    "IE-PROD-001",
                    "Rooster Potatoes (Sold per kg)",
                    "rooster-potatoes-kg",
                    "Meath Harvest",
                    "Floury Irish Rooster potatoes weighed per kilogram.",
                    PricingUnit.KG,
                    "per kg",
                    Decimal("1.90"),
                    Decimal("0.00"),
                    ["vegan", "gluten-free"],
                    Decimal("80.000"),
                ),
                (
                    drinks.id,
                    std_tax.id,
                    "IE-DRINK-001",
                    "Sparkling Wicklow Spring Water 500ml",
                    "sparkling-wicklow-spring-500ml",
                    "Wicklow Springs",
                    "Includes €0.15 Re-turn Deposit Return Scheme bottle fee (0% VAT).",
                    PricingUnit.UNIT,
                    "500ml bottle",
                    Decimal("1.50"),
                    Decimal("0.15"),
                    ["vegan", "gluten-free"],
                    Decimal("100.000"),
                ),
                (
                    drinks.id,
                    std_tax.id,
                    "IE-DRINK-002",
                    "Craft Ginger Beer 4x330ml Cans",
                    "craft-ginger-beer-4pack",
                    "Dublin Brew Co",
                    "Non-alcoholic craft ginger beer including 4x €0.15 DRS deposit.",
                    PricingUnit.UNIT,
                    "4 x 330ml pack",
                    Decimal("6.40"),
                    Decimal("0.60"),
                    ["vegan"],
                    Decimal("45.000"),
                ),
            ]
            for (
                cat_id,
                tax_id,
                sku,
                name,
                slug,
                brand,
                desc,
                unit,
                label,
                price,
                deposit,
                tags,
                stock,
            ) in products:
                await _upsert_product_and_inventory(
                    session,
                    category_id=cat_id,
                    tax_category_id=tax_id,
                    sku=sku,
                    name=name,
                    slug=slug,
                    brand=brand,
                    description=desc,
                    pricing_unit=unit,
                    unit_display_label=label,
                    unit_price_incl_vat=price,
                    deposit_amount_eur=deposit,
                    dietary_tags=tags,
                    initial_stock=stock,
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

            # 5. Rolling Delivery and Collection slots for next 3 days
            today_dublin = now.date()
            slot_count = 0
            for day_offset in range(1, 4):
                slot_day = today_dublin + timedelta(days=day_offset)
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
                "products_seeded": len(products),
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
