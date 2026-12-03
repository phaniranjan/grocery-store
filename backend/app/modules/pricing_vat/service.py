from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.core.money import ZERO_EUR, quantize_eur
from app.core.security import UserRole
from app.core.uow import UnitOfWork
from app.modules.audit.models import AuditLogModel
from app.modules.audit.repository import AuditLogRepository, SqlAlchemyAuditLogRepository
from app.modules.catalogue.schemas import ProductResponse
from app.modules.catalogue.service import build_product_response, normalize_ip_for_inet
from app.modules.pricing_vat.calculator import (
    BasketPriceBreakdown,
    PricableLineInput,
    calculate_basket_pricing,
    ensure_tax_configuration_confirmed,
)
from app.modules.pricing_vat.models import (
    DeliveryVatMode,
    StoreSettingsModel,
    TaxCategoryModel,
    VatRoundingMode,
)
from app.modules.pricing_vat.repository import (
    PricingVatRepository,
    SqlAlchemyPricingVatRepository,
)
from app.modules.pricing_vat.schemas import (
    ProductPriceUpdateRequest,
    StoreSettingsResponse,
    StoreSettingsUpdateRequest,
    TaxCategoryCreateRequest,
    TaxCategoryResponse,
    TaxCategoryUpdateRequest,
)

_STORE_SETTINGS_AUDIT_ENTITY_ID = UUID("00000000-0000-0000-0000-000000000001")


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _tax_category_state(cat: TaxCategoryModel) -> dict[str, Any]:
    return {
        "code": cat.code,
        "name": cat.name,
        "rate": str(cat.rate),
        "is_active": cat.is_active,
    }


def _store_settings_state(settings: StoreSettingsModel) -> dict[str, Any]:
    return {
        "store_name": settings.store_name,
        "min_order_eur": str(settings.min_order_eur),
        "delivery_fee_eur": str(settings.delivery_fee_eur),
        "free_delivery_threshold_eur": (
            str(settings.free_delivery_threshold_eur)
            if settings.free_delivery_threshold_eur is not None
            else None
        ),
        "collection_fee_eur": str(settings.collection_fee_eur),
        "delivery_vat_mode": settings.delivery_vat_mode,
        "vat_rounding_mode": settings.vat_rounding_mode,
        "tax_config_confirmed": settings.tax_config_confirmed,
        "tax_confirmed_at": (
            settings.tax_confirmed_at.isoformat() if settings.tax_confirmed_at is not None else None
        ),
        "allowed_eircode_prefixes": list(settings.allowed_eircode_prefixes),
    }


def _to_store_settings_response(settings: StoreSettingsModel) -> StoreSettingsResponse:
    return StoreSettingsResponse(
        id=settings.id,
        store_name=settings.store_name,
        min_order_eur=quantize_eur(settings.min_order_eur),
        delivery_fee_eur=quantize_eur(settings.delivery_fee_eur),
        free_delivery_threshold_eur=(
            quantize_eur(settings.free_delivery_threshold_eur)
            if settings.free_delivery_threshold_eur is not None
            else None
        ),
        collection_fee_eur=quantize_eur(settings.collection_fee_eur),
        delivery_vat_mode=(
            DeliveryVatMode(settings.delivery_vat_mode)
            if settings.delivery_vat_mode is not None
            else None
        ),
        vat_rounding_mode=(
            VatRoundingMode(settings.vat_rounding_mode)
            if settings.vat_rounding_mode is not None
            else None
        ),
        tax_config_confirmed=settings.tax_config_confirmed,
        tax_confirmed_at=settings.tax_confirmed_at,
        allowed_eircode_prefixes=list(settings.allowed_eircode_prefixes),
        updated_at=settings.updated_at,
    )


class PricingVatService:
    """Service for configurable VAT categories, product pricing/DRS, and store tax settings."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        pricing_repo_factory: Callable[
            [Any], PricingVatRepository
        ] = SqlAlchemyPricingVatRepository,
        audit_repo_factory: Callable[[Any], AuditLogRepository] = SqlAlchemyAuditLogRepository,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._pricing_repo_factory = pricing_repo_factory
        self._audit_repo_factory = audit_repo_factory
        self._clock = clock

    async def list_tax_categories(self, *, active_only: bool = False) -> list[TaxCategoryResponse]:
        """List configured VAT categories ordered by rate ascending."""
        async with self._uow_factory() as uow:
            repo = self._pricing_repo_factory(uow.session)
            rows = await repo.list_tax_categories(active_only=active_only)
            return [TaxCategoryResponse.model_validate(row) for row in rows]

    async def create_tax_category(
        self,
        payload: TaxCategoryCreateRequest,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None,
        request_id: str | None,
    ) -> TaxCategoryResponse:
        """Create a configurable VAT category and append an audit log entry."""
        now = self._clock()
        async with self._uow_factory() as uow:
            repo = self._pricing_repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            if await repo.get_tax_category_by_code(payload.code) is not None:
                raise ConflictError(
                    "A tax category with this code already exists.",
                    code="TAX_CATEGORY_CODE_EXISTS",
                )

            category = TaxCategoryModel(
                id=uuid4(),
                code=payload.code,
                name=payload.name,
                rate=payload.rate,
                is_active=payload.is_active,
            )
            try:
                created = await repo.add_tax_category(category)
                await audit_repo.add_entry(
                    AuditLogModel(
                        id=uuid4(),
                        actor_user_id=actor_user_id,
                        actor_role=actor_role.value,
                        action="TAX_CATEGORY_CREATED",
                        entity_type="tax_category",
                        entity_id=created.id,
                        before_state=None,
                        after_state=_tax_category_state(created),
                        ip_address=normalize_ip_for_inet(ip_address),
                        request_id=request_id[:64] if request_id else None,
                        created_at=now,
                    )
                )
                await uow.commit()
            except IntegrityError as exc:
                await uow.rollback()
                raise ConflictError(
                    "A tax category with this code already exists.",
                    code="TAX_CATEGORY_CODE_EXISTS",
                ) from exc
            return TaxCategoryResponse.model_validate(created)

    async def update_tax_category(
        self,
        tax_category_id: UUID,
        payload: TaxCategoryUpdateRequest,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None,
        request_id: str | None,
    ) -> TaxCategoryResponse:
        """Update a VAT category while protecting confirmed STANDARD_23 store dependency."""
        now = self._clock()
        async with self._uow_factory() as uow:
            repo = self._pricing_repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            category = await repo.get_tax_category_by_id(tax_category_id, for_update=True)
            if category is None:
                raise NotFoundError("Tax category not found.", code="TAX_CATEGORY_NOT_FOUND")

            before_state = _tax_category_state(category)

            if (
                payload.code is not None
                and payload.code != category.code
                and await repo.get_tax_category_by_code(payload.code) is not None
            ):
                raise ConflictError(
                    "A tax category with this code already exists.",
                    code="TAX_CATEGORY_CODE_EXISTS",
                )

            resulting_code = payload.code if payload.code is not None else category.code
            resulting_active = (
                payload.is_active if payload.is_active is not None else category.is_active
            )

            settings = await repo.get_store_settings()
            if (
                settings is not None
                and settings.tax_config_confirmed
                and settings.delivery_vat_mode == DeliveryVatMode.STANDARD_23.value
                and category.code == DeliveryVatMode.STANDARD_23.value
                and (not resulting_active or resulting_code != DeliveryVatMode.STANDARD_23.value)
            ):
                raise ConflictError(
                    "Cannot deactivate or rename STANDARD_23 while store delivery_vat_mode "
                    "depends on it.",
                    code="TAX_CATEGORY_IN_USE",
                )

            if payload.code is not None:
                category.code = payload.code
            if payload.name is not None:
                category.name = payload.name
            if payload.rate is not None:
                category.rate = payload.rate
            if payload.is_active is not None:
                category.is_active = payload.is_active

            await audit_repo.add_entry(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="TAX_CATEGORY_UPDATED",
                    entity_type="tax_category",
                    entity_id=category.id,
                    before_state=before_state,
                    after_state=_tax_category_state(category),
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id[:64] if request_id else None,
                    created_at=now,
                )
            )
            try:
                await uow.commit()
            except IntegrityError as exc:
                await uow.rollback()
                raise ConflictError(
                    "A tax category with this code already exists.",
                    code="TAX_CATEGORY_CODE_EXISTS",
                ) from exc
            return TaxCategoryResponse.model_validate(category)

    async def update_product_price(
        self,
        product_id: UUID,
        payload: ProductPriceUpdateRequest,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None,
        request_id: str | None,
    ) -> ProductResponse:
        """Update retail VAT-inclusive price, per-unit DRS deposit, and VAT category."""
        now = self._clock()
        async with self._uow_factory() as uow:
            repo = self._pricing_repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            product_row = await repo.get_product_with_inventory_for_update(product_id)
            if product_row is None:
                raise NotFoundError("Product not found.", code="PRODUCT_NOT_FOUND")
            product, inventory = product_row

            tax_category = await repo.get_tax_category_by_id(payload.tax_category_id)
            if tax_category is None:
                raise NotFoundError("Tax category not found.", code="TAX_CATEGORY_NOT_FOUND")
            if not tax_category.is_active:
                raise ValidationDomainError(
                    "Cannot assign an inactive tax category to product pricing.",
                    code="INACTIVE_TAX_CATEGORY",
                )

            previous_tax = await repo.get_tax_category_by_id(product.tax_category_id)
            before_state: dict[str, Any] = {
                "unit_price_incl_vat": str(product.unit_price_incl_vat),
                "compare_at_price": (
                    str(product.compare_at_price) if product.compare_at_price is not None else None
                ),
                "deposit_amount_eur": str(product.deposit_amount_eur),
                "tax_category_id": str(product.tax_category_id),
                "tax_category_code": previous_tax.code if previous_tax else None,
            }

            product.unit_price_incl_vat = payload.unit_price_incl_vat
            product.compare_at_price = payload.compare_at_price
            product.deposit_amount_eur = payload.deposit_amount_eur
            product.tax_category_id = tax_category.id
            product.updated_at = now

            after_state: dict[str, Any] = {
                "unit_price_incl_vat": str(product.unit_price_incl_vat),
                "compare_at_price": (
                    str(product.compare_at_price) if product.compare_at_price is not None else None
                ),
                "deposit_amount_eur": str(product.deposit_amount_eur),
                "tax_category_id": str(product.tax_category_id),
                "tax_category_code": tax_category.code,
            }

            await audit_repo.add_entry(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="PRODUCT_PRICE_UPDATED",
                    entity_type="product",
                    entity_id=product.id,
                    before_state=before_state,
                    after_state=after_state,
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id[:64] if request_id else None,
                    created_at=now,
                )
            )
            await uow.commit()
            return build_product_response(product, tax_category, inventory)

    async def get_store_settings(self) -> StoreSettingsResponse:
        """Return persisted singleton store settings or unconfirmed default configuration."""
        now = self._clock()
        async with self._uow_factory() as uow:
            repo = self._pricing_repo_factory(uow.session)
            settings = await repo.get_store_settings()
            if settings is None:
                return StoreSettingsResponse(
                    id=1,
                    store_name="Grocery Store",
                    min_order_eur=ZERO_EUR,
                    delivery_fee_eur=ZERO_EUR,
                    free_delivery_threshold_eur=None,
                    collection_fee_eur=ZERO_EUR,
                    delivery_vat_mode=None,
                    vat_rounding_mode=None,
                    tax_config_confirmed=False,
                    tax_confirmed_at=None,
                    allowed_eircode_prefixes=[],
                    updated_at=now,
                )
            return _to_store_settings_response(settings)

    async def update_store_settings(
        self,
        payload: StoreSettingsUpdateRequest,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None,
        request_id: str | None,
    ) -> StoreSettingsResponse:
        """Update store commercial fees, tax policy modes, and formal tax confirmation."""
        now = self._clock()
        async with self._uow_factory() as uow:
            repo = self._pricing_repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            settings = await repo.get_or_create_store_settings_for_update()
            before_state = _store_settings_state(settings)

            resulting_delivery_vat_mode = (
                payload.delivery_vat_mode.value
                if payload.delivery_vat_mode is not None
                else (
                    None
                    if "delivery_vat_mode" in payload.model_fields_set
                    else settings.delivery_vat_mode
                )
            )
            resulting_vat_rounding_mode = (
                payload.vat_rounding_mode.value
                if payload.vat_rounding_mode is not None
                else (
                    None
                    if "vat_rounding_mode" in payload.model_fields_set
                    else settings.vat_rounding_mode
                )
            )
            tax_settings_changed = (
                resulting_delivery_vat_mode != settings.delivery_vat_mode
                or resulting_vat_rounding_mode != settings.vat_rounding_mode
            )
            was_confirmed = settings.tax_config_confirmed

            if was_confirmed and tax_settings_changed:
                if payload.tax_config_confirmed is True:
                    raise ValidationDomainError(
                        "Changing a confirmed tax setting invalidates prior confirmation; "
                        "save the updated tax setting before reconfirming.",
                        code="TAX_RECONFIRMATION_REQUIRED",
                    )
                resulting_confirmed = False
            else:
                resulting_confirmed = (
                    payload.tax_config_confirmed
                    if payload.tax_config_confirmed is not None
                    else settings.tax_config_confirmed
                )

            if resulting_confirmed and (
                resulting_delivery_vat_mode is None or resulting_vat_rounding_mode is None
            ):
                raise ValidationDomainError(
                    "Both delivery_vat_mode and vat_rounding_mode must be set before confirming "
                    "tax configuration.",
                    code="INCOMPLETE_TAX_CONFIGURATION",
                )

            if (
                resulting_confirmed
                and resulting_delivery_vat_mode == DeliveryVatMode.STANDARD_23.value
                and await repo.get_tax_category_by_code(
                    DeliveryVatMode.STANDARD_23.value, active_only=True
                )
                is None
            ):
                raise ValidationDomainError(
                    "Active tax category 'STANDARD_23' is required when delivery_vat_mode "
                    "is STANDARD_23.",
                    code="STANDARD_TAX_CATEGORY_MISSING",
                )

            if payload.store_name is not None:
                settings.store_name = payload.store_name
            if payload.min_order_eur is not None:
                settings.min_order_eur = payload.min_order_eur
            if payload.delivery_fee_eur is not None:
                settings.delivery_fee_eur = payload.delivery_fee_eur
            if "free_delivery_threshold_eur" in payload.model_fields_set:
                settings.free_delivery_threshold_eur = payload.free_delivery_threshold_eur
            if payload.collection_fee_eur is not None:
                settings.collection_fee_eur = payload.collection_fee_eur
            if "delivery_vat_mode" in payload.model_fields_set:
                settings.delivery_vat_mode = resulting_delivery_vat_mode
            if "vat_rounding_mode" in payload.model_fields_set:
                settings.vat_rounding_mode = resulting_vat_rounding_mode
            if payload.allowed_eircode_prefixes is not None:
                settings.allowed_eircode_prefixes = list(payload.allowed_eircode_prefixes)

            settings.tax_config_confirmed = resulting_confirmed
            if not resulting_confirmed:
                settings.tax_confirmed_at = None
            elif not was_confirmed:
                settings.tax_confirmed_at = now
            settings.updated_at = now

            await audit_repo.add_entry(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="STORE_SETTINGS_UPDATED",
                    entity_type="store_settings",
                    entity_id=_STORE_SETTINGS_AUDIT_ENTITY_ID,
                    before_state=before_state,
                    after_state=_store_settings_state(settings),
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id[:64] if request_id else None,
                    created_at=now,
                )
            )
            await uow.commit()
            return _to_store_settings_response(settings)

    async def quote_basket(
        self,
        lines: Sequence[PricableLineInput],
        *,
        discount_amount: Decimal = ZERO_EUR,
        delivery_fee_incl_vat: Decimal | None = None,
    ) -> BasketPriceBreakdown:
        """Calculate authoritative VAT, DRS, and delivery totals under confirmed DB tax config."""
        async with self._uow_factory() as uow:
            repo = self._pricing_repo_factory(uow.session)
            settings = await repo.get_store_settings()
            vat_rounding_mode, delivery_vat_mode = ensure_tax_configuration_confirmed(settings)
            assert settings is not None

            standard_23_rate: Decimal | None = None
            if delivery_vat_mode == DeliveryVatMode.STANDARD_23:
                std_cat = await repo.get_tax_category_by_code(
                    DeliveryVatMode.STANDARD_23.value, active_only=True
                )
                standard_23_rate = std_cat.rate if std_cat is not None else None

            resolved_delivery_fee = delivery_fee_incl_vat
            if resolved_delivery_fee is None:
                merchandise_subtotal = sum(
                    (quantize_eur(line.unit_price_incl_vat * line.ordered_qty) for line in lines),
                    start=ZERO_EUR,
                )
                if (
                    settings.free_delivery_threshold_eur is not None
                    and merchandise_subtotal >= settings.free_delivery_threshold_eur
                ):
                    resolved_delivery_fee = ZERO_EUR
                else:
                    resolved_delivery_fee = quantize_eur(settings.delivery_fee_eur)

            return calculate_basket_pricing(
                lines,
                discount_amount=discount_amount,
                delivery_fee_incl_vat=resolved_delivery_fee,
                vat_rounding_mode=vat_rounding_mode,
                delivery_vat_mode=delivery_vat_mode,
                standard_23_rate=standard_23_rate,
            )
