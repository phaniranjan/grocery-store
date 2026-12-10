import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.core.security import UserRole
from app.core.uow import UnitOfWork
from app.modules.audit.models import AuditLogModel
from app.modules.audit.models import normalize_ip_for_inet as normalize_ip_for_inet
from app.modules.audit.repository import AuditLogRepository, SqlAlchemyAuditLogRepository
from app.modules.catalogue.models import (
    CatalogueMediaAssetModel,
    CategoryModel,
    PricingUnit,
    ProductModel,
)
from app.modules.catalogue.repository import CatalogueRepository, SqlAlchemyCatalogueRepository
from app.modules.catalogue.schemas import (
    CategoryCreateRequest,
    CategoryResponse,
    CategoryTreeNodeResponse,
    CategoryUpdateRequest,
    ProductCreateRequest,
    ProductListQuery,
    ProductListResponse,
    ProductResponse,
    ProductUpdateRequest,
    TaxCategorySummaryResponse,
)
from app.modules.catalogue.storage import (
    LocalMediaStorageProvider,
    MediaStorageProvider,
    generate_product_image_storage_key,
    validate_and_sniff_image,
    validate_storage_key,
)
from app.modules.inventory.models import InventoryItemModel
from app.modules.pricing_vat.models import TaxCategoryModel

_ZERO_QTY = Decimal("0.000")
logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _slugify(value: str, *, max_length: int) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")
    slug = slug[:max_length].strip("-")
    if not slug:
        raise ValidationDomainError(
            "Unable to derive a valid URL slug from the provided name.",
            code="INVALID_SLUG",
        )
    return slug


def _to_product_response(
    product: ProductModel,
    tax_category: TaxCategoryModel,
    inventory: InventoryItemModel,
) -> ProductResponse:
    available_qty = max(_ZERO_QTY, inventory.on_hand_qty - inventory.reserved_qty).quantize(
        Decimal("0.001")
    )
    in_stock = available_qty > _ZERO_QTY
    low_stock = available_qty <= inventory.low_stock_threshold
    return ProductResponse(
        id=product.id,
        category_id=product.category_id,
        tax_category_id=product.tax_category_id,
        tax_category=TaxCategorySummaryResponse.model_validate(tax_category),
        sku=product.sku,
        barcode=product.barcode,
        name=product.name,
        slug=product.slug,
        brand=product.brand,
        description=product.description,
        pricing_unit=PricingUnit(product.pricing_unit),
        unit_display_label=product.unit_display_label,
        estimated_weight_grams=product.estimated_weight_grams,
        unit_price_incl_vat=product.unit_price_incl_vat,
        compare_at_price=product.compare_at_price,
        deposit_amount_eur=product.deposit_amount_eur,
        allergens=list(product.allergens),
        dietary_tags=list(product.dietary_tags),
        ingredients_text=product.ingredients_text,
        nutrition_info=product.nutrition_info,
        image_url=product.image_url,
        is_age_restricted=product.is_age_restricted,
        is_active=product.is_active,
        available_qty=available_qty,
        in_stock=in_stock,
        low_stock=low_stock,
        created_at=product.created_at,
        updated_at=product.updated_at,
    )


build_product_response = _to_product_response


class CatalogueService:
    """Domain service managing 2-level categories and grocery product catalogue."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        catalogue_repo_factory: Callable[
            [Any], CatalogueRepository
        ] = SqlAlchemyCatalogueRepository,
        audit_repo_factory: Callable[[Any], AuditLogRepository] = SqlAlchemyAuditLogRepository,
        clock: Callable[[], datetime] = _utc_now,
        media_storage: MediaStorageProvider | None = None,
        max_image_upload_bytes: int = 5 * 1024 * 1024,
    ) -> None:
        self._uow_factory = uow_factory
        self._catalogue_repo_factory = catalogue_repo_factory
        self._audit_repo_factory = audit_repo_factory
        self._clock = clock
        self._media_storage: MediaStorageProvider = media_storage or LocalMediaStorageProvider()
        self._max_image_upload_bytes = max_image_upload_bytes

    def _build_category_tree(
        self, category_dtos: list[CategoryResponse]
    ) -> list[CategoryTreeNodeResponse]:
        roots: list[CategoryTreeNodeResponse] = []
        children_by_parent: dict[UUID, list[CategoryResponse]] = {}
        for category in category_dtos:
            if category.parent_id is None:
                roots.append(
                    CategoryTreeNodeResponse(
                        **category.model_dump(),
                        children=[],
                    )
                )
            else:
                children_by_parent.setdefault(category.parent_id, []).append(category)

        for root in roots:
            root.children = children_by_parent.get(root.id, [])
        return roots

    async def list_category_tree(self) -> list[CategoryTreeNodeResponse]:
        """Return active categories arranged as a nested 2-level tree."""
        async with self._uow_factory() as uow:
            repo = self._catalogue_repo_factory(uow.session)
            categories = await repo.list_categories(include_inactive=False)
            # Materialize DTOs before UoW exit closes/rolls back the session and expires ORM rows.
            category_dtos = [CategoryResponse.model_validate(cat) for cat in categories]

        return self._build_category_tree(category_dtos)

    async def list_admin_category_tree(self) -> list[CategoryTreeNodeResponse]:
        """Return all categories (active and inactive) arranged as a nested 2-level tree."""
        async with self._uow_factory() as uow:
            repo = self._catalogue_repo_factory(uow.session)
            categories = await repo.list_categories(include_inactive=True)
            category_dtos = [CategoryResponse.model_validate(cat) for cat in categories]

        return self._build_category_tree(category_dtos)

    async def create_category(
        self,
        payload: CategoryCreateRequest,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None,
        request_id: str | None,
    ) -> CategoryResponse:
        """Create a root or child category while enforcing max depth = 2 and unique slug."""
        now = self._clock()
        slug = payload.slug or _slugify(payload.name, max_length=140)

        async with self._uow_factory() as uow:
            repo = self._catalogue_repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            if payload.parent_id is not None:
                parent = await repo.get_category_by_id(payload.parent_id)
                if parent is None:
                    raise NotFoundError(
                        "Parent category not found.",
                        code="CATEGORY_NOT_FOUND",
                    )
                if parent.parent_id is not None:
                    raise ValidationDomainError(
                        "Category hierarchy cannot exceed 2 levels.",
                        code="INVALID_CATEGORY_HIERARCHY",
                    )

            if await repo.get_category_by_slug(slug) is not None:
                raise ConflictError(
                    "A category with this slug already exists.",
                    code="CATEGORY_SLUG_EXISTS",
                )

            category = CategoryModel(
                id=uuid4(),
                parent_id=payload.parent_id,
                name=payload.name,
                slug=slug,
                image_url=payload.image_url,
                sort_order=payload.sort_order,
                is_active=payload.is_active,
                created_at=now,
            )

            try:
                created = await repo.add_category(category)
            except IntegrityError as exc:
                await uow.rollback()
                raise ConflictError(
                    "A category with this slug already exists.",
                    code="CATEGORY_SLUG_EXISTS",
                ) from exc

            await audit_repo.add_entry(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="CATEGORY_CREATED",
                    entity_type="category",
                    entity_id=created.id,
                    before_state=None,
                    after_state={
                        "name": created.name,
                        "slug": created.slug,
                        "parent_id": str(created.parent_id) if created.parent_id else None,
                        "sort_order": created.sort_order,
                        "is_active": created.is_active,
                    },
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id[:64] if request_id else None,
                    created_at=now,
                )
            )
            await uow.commit()
            return CategoryResponse.model_validate(created)

    async def update_category(
        self,
        category_id: UUID,
        payload: CategoryUpdateRequest,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None,
        request_id: str | None,
    ) -> CategoryResponse:
        """Update category metadata or sort order while enforcing hierarchy and slug rules."""
        now = self._clock()
        async with self._uow_factory() as uow:
            repo = self._catalogue_repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            category = await repo.get_category_by_id(category_id, for_update=True)
            if category is None:
                raise NotFoundError("Category not found.", code="CATEGORY_NOT_FOUND")

            before_state: dict[str, Any] = {
                "name": category.name,
                "slug": category.slug,
                "parent_id": str(category.parent_id) if category.parent_id else None,
                "sort_order": category.sort_order,
                "is_active": category.is_active,
            }

            if "parent_id" in payload.model_fields_set:
                if payload.parent_id == category.id:
                    raise ValidationDomainError(
                        "A category cannot be its own parent.",
                        code="INVALID_CATEGORY_HIERARCHY",
                    )
                if payload.parent_id is not None:
                    if await repo.has_child_categories(category.id):
                        raise ValidationDomainError(
                            "Cannot nest a category that already has child categories.",
                            code="INVALID_CATEGORY_HIERARCHY",
                        )
                    parent = await repo.get_category_by_id(payload.parent_id)
                    if parent is None:
                        raise NotFoundError(
                            "Parent category not found.",
                            code="CATEGORY_NOT_FOUND",
                        )
                    if parent.parent_id is not None:
                        raise ValidationDomainError(
                            "Category hierarchy cannot exceed 2 levels.",
                            code="INVALID_CATEGORY_HIERARCHY",
                        )
                category.parent_id = payload.parent_id

            if payload.name is not None:
                category.name = payload.name
            if payload.slug is not None and payload.slug != category.slug:
                if await repo.get_category_by_slug(payload.slug) is not None:
                    raise ConflictError(
                        "A category with this slug already exists.",
                        code="CATEGORY_SLUG_EXISTS",
                    )
                category.slug = payload.slug
            if "image_url" in payload.model_fields_set:
                category.image_url = payload.image_url
            if payload.sort_order is not None:
                category.sort_order = payload.sort_order
            if payload.is_active is not None:
                category.is_active = payload.is_active

            await audit_repo.add_entry(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="CATEGORY_UPDATED",
                    entity_type="category",
                    entity_id=category.id,
                    before_state=before_state,
                    after_state={
                        "name": category.name,
                        "slug": category.slug,
                        "parent_id": str(category.parent_id) if category.parent_id else None,
                        "sort_order": category.sort_order,
                        "is_active": category.is_active,
                    },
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
                    "A category with this slug already exists.",
                    code="CATEGORY_SLUG_EXISTS",
                ) from exc

            return CategoryResponse.model_validate(category)

    async def delete_category(
        self,
        category_id: UUID,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None,
        request_id: str | None,
    ) -> None:
        """Delete an empty category if no child categories or products reference it."""
        now = self._clock()
        async with self._uow_factory() as uow:
            repo = self._catalogue_repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            category = await repo.get_category_by_id(category_id, for_update=True)
            if category is None:
                raise NotFoundError("Category not found.", code="CATEGORY_NOT_FOUND")

            if await repo.has_child_categories(category.id) or await repo.has_products_in_category(
                category.id
            ):
                raise ConflictError(
                    "Category cannot be deleted while referenced by child categories or products.",
                    code="CATEGORY_IN_USE",
                )

            before_state: dict[str, Any] = {
                "name": category.name,
                "slug": category.slug,
                "parent_id": str(category.parent_id) if category.parent_id else None,
            }

            try:
                await repo.delete_category(category)
            except IntegrityError as exc:
                await uow.rollback()
                raise ConflictError(
                    "Category cannot be deleted while referenced by child categories or products.",
                    code="CATEGORY_IN_USE",
                ) from exc

            await audit_repo.add_entry(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="CATEGORY_DELETED",
                    entity_type="category",
                    entity_id=category_id,
                    before_state=before_state,
                    after_state=None,
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id[:64] if request_id else None,
                    created_at=now,
                )
            )
            await uow.commit()

    async def create_product(
        self,
        payload: ProductCreateRequest,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None,
        request_id: str | None,
    ) -> ProductResponse:
        """Create a catalogue product and its 1:1 initial inventory item atomically."""
        now = self._clock()
        slug = payload.slug or _slugify(payload.name, max_length=220)

        async with self._uow_factory() as uow:
            repo = self._catalogue_repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            if await repo.get_category_by_id(payload.category_id) is None:
                raise NotFoundError("Category not found.", code="CATEGORY_NOT_FOUND")

            tax_category = await repo.get_tax_category_by_id(payload.tax_category_id)
            if tax_category is None:
                raise NotFoundError("Tax category not found.", code="TAX_CATEGORY_NOT_FOUND")

            if await repo.get_product_by_sku(payload.sku) is not None:
                raise ConflictError(
                    "A product with this SKU already exists.",
                    code="PRODUCT_SKU_EXISTS",
                )
            if await repo.get_product_by_slug(slug) is not None:
                raise ConflictError(
                    "A product with this slug already exists.",
                    code="PRODUCT_SLUG_EXISTS",
                )

            product = ProductModel(
                id=uuid4(),
                category_id=payload.category_id,
                tax_category_id=payload.tax_category_id,
                sku=payload.sku,
                barcode=payload.barcode,
                name=payload.name,
                slug=slug,
                brand=payload.brand,
                description=payload.description,
                pricing_unit=payload.pricing_unit.value,
                unit_display_label=payload.unit_display_label,
                estimated_weight_grams=payload.estimated_weight_grams,
                unit_price_incl_vat=payload.unit_price_incl_vat,
                compare_at_price=payload.compare_at_price,
                deposit_amount_eur=payload.deposit_amount_eur,
                allergens=list(payload.allergens),
                dietary_tags=list(payload.dietary_tags),
                image_url=payload.image_url,
                is_age_restricted=payload.is_age_restricted,
                is_active=payload.is_active,
                created_at=now,
                updated_at=now,
            )

            try:
                created_product = await repo.add_product(product)
                inventory = InventoryItemModel(
                    product_id=created_product.id,
                    on_hand_qty=payload.initial_stock_qty,
                    reserved_qty=_ZERO_QTY,
                    low_stock_threshold=payload.low_stock_threshold,
                    version=1,
                    updated_at=now,
                )
                created_inventory = await repo.add_inventory_item(inventory)
            except IntegrityError as exc:
                await uow.rollback()
                raise ConflictError(
                    "A product with this SKU or slug already exists.",
                    code="PRODUCT_CONFLICT",
                ) from exc

            await audit_repo.add_entry(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="PRODUCT_CREATED",
                    entity_type="product",
                    entity_id=created_product.id,
                    before_state=None,
                    after_state={
                        "sku": created_product.sku,
                        "name": created_product.name,
                        "slug": created_product.slug,
                        "unit_price_incl_vat": str(created_product.unit_price_incl_vat),
                        "is_active": created_product.is_active,
                    },
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id[:64] if request_id else None,
                    created_at=now,
                )
            )
            await uow.commit()
            return _to_product_response(created_product, tax_category, created_inventory)

    async def update_product(
        self,
        product_id: UUID,
        payload: ProductUpdateRequest,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None,
        request_id: str | None,
    ) -> ProductResponse:
        """Update product metadata or soft-deactivate it, logging an audit entry."""
        now = self._clock()
        async with self._uow_factory() as uow:
            repo = self._catalogue_repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            detail = await repo.get_product_detail(
                product_id, include_inactive=True, for_update=True
            )
            if detail is None:
                raise NotFoundError("Product not found.", code="PRODUCT_NOT_FOUND")
            product, tax_category, inventory = detail

            before_state: dict[str, Any] = {
                "name": product.name,
                "slug": product.slug,
                "category_id": str(product.category_id),
                "image_url": product.image_url,
                "is_active": product.is_active,
            }

            if payload.category_id is not None:
                if await repo.get_category_by_id(payload.category_id) is None:
                    raise NotFoundError("Category not found.", code="CATEGORY_NOT_FOUND")
                product.category_id = payload.category_id

            effective_unit = (
                payload.pricing_unit.value
                if payload.pricing_unit is not None
                else product.pricing_unit
            )
            effective_weight = (
                payload.estimated_weight_grams
                if "estimated_weight_grams" in payload.model_fields_set
                else product.estimated_weight_grams
            )
            if effective_unit == PricingUnit.KG.value and (
                effective_weight is None or effective_weight <= 0
            ):
                raise ValidationDomainError(
                    "estimated_weight_grams > 0 is required when pricing_unit is KG.",
                    code="INVALID_PRODUCT_WEIGHT",
                )

            if payload.slug is not None and payload.slug != product.slug:
                if await repo.get_product_by_slug(payload.slug) is not None:
                    raise ConflictError(
                        "A product with this slug already exists.",
                        code="PRODUCT_SLUG_EXISTS",
                    )
                product.slug = payload.slug

            if "barcode" in payload.model_fields_set:
                product.barcode = payload.barcode
            if payload.name is not None:
                product.name = payload.name
            if "brand" in payload.model_fields_set:
                product.brand = payload.brand
            if "description" in payload.model_fields_set:
                product.description = payload.description
            if payload.pricing_unit is not None:
                product.pricing_unit = payload.pricing_unit.value
            if payload.unit_display_label is not None:
                product.unit_display_label = payload.unit_display_label
            if "estimated_weight_grams" in payload.model_fields_set:
                product.estimated_weight_grams = payload.estimated_weight_grams
            if payload.allergens is not None:
                product.allergens = list(payload.allergens)
            if payload.dietary_tags is not None:
                product.dietary_tags = list(payload.dietary_tags)
            if "image_url" in payload.model_fields_set:
                product.image_url = payload.image_url
            if payload.is_age_restricted is not None:
                product.is_age_restricted = payload.is_age_restricted
            if payload.is_active is not None:
                product.is_active = payload.is_active
            product.updated_at = now

            await audit_repo.add_entry(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="PRODUCT_UPDATED",
                    entity_type="product",
                    entity_id=product.id,
                    before_state=before_state,
                    after_state={
                        "name": product.name,
                        "slug": product.slug,
                        "category_id": str(product.category_id),
                        "image_url": product.image_url,
                        "is_active": product.is_active,
                    },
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
                    "A product with this slug already exists.",
                    code="PRODUCT_SLUG_EXISTS",
                ) from exc

            return _to_product_response(product, tax_category, inventory)

    async def get_public_product(self, product_id: UUID) -> ProductResponse:
        """Fetch an active storefront product detail by ID."""
        async with self._uow_factory() as uow:
            repo = self._catalogue_repo_factory(uow.session)
            detail = await repo.get_product_detail(product_id, include_inactive=False)
            if detail is None:
                raise NotFoundError("Product not found.", code="PRODUCT_NOT_FOUND")
            return _to_product_response(*detail)

    async def list_public_products(self, query: ProductListQuery) -> ProductListResponse:
        """Search and filter active storefront products."""
        return await self._list_products(
            query,
            include_inactive=False,
            is_active=True,
            tax_category_id=None,
        )

    async def list_admin_products(
        self,
        query: ProductListQuery,
        *,
        is_active: bool | None = None,
        tax_category_id: UUID | None = None,
    ) -> ProductListResponse:
        """Search and filter all admin products (including hidden/inactive SKUs)."""
        return await self._list_products(
            query,
            include_inactive=True,
            is_active=is_active,
            tax_category_id=tax_category_id,
        )

    async def _list_products(
        self,
        query: ProductListQuery,
        *,
        include_inactive: bool,
        is_active: bool | None,
        tax_category_id: UUID | None,
    ) -> ProductListResponse:
        async with self._uow_factory() as uow:
            repo = self._catalogue_repo_factory(uow.session)

            category_ids: list[UUID] | None = None
            if query.category_id is not None:
                child_ids = await repo.list_child_category_ids(query.category_id)
                category_ids = [query.category_id, *child_ids]

            dietary_tags = [tag.strip() for tag in query.dietary if tag.strip()]
            rows, total = await repo.list_products(
                q=query.q,
                category_ids=category_ids,
                dietary=dietary_tags or None,
                in_stock_only=query.in_stock_only,
                sort=query.sort,
                limit=query.limit,
                offset=query.offset,
                include_inactive=include_inactive,
                is_active=is_active,
                tax_category_id=tax_category_id,
            )

            return ProductListResponse(
                items=[_to_product_response(*row) for row in rows],
                total=total,
                limit=query.limit,
                offset=query.offset,
            )

    async def upload_product_image(
        self,
        product_id: UUID,
        *,
        content: bytes,
        filename: str | None,
        declared_content_type: str | None,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None,
        request_id: str | None,
    ) -> ProductResponse:
        """Validate, store, and bind a product image while cleaning up any replaced asset."""
        validated = validate_and_sniff_image(
            content,
            filename=filename,
            declared_content_type=declared_content_type,
            max_bytes=self._max_image_upload_bytes,
        )
        now = self._clock()
        storage_key = generate_product_image_storage_key(product_id, validated.extension)
        stored = await self._media_storage.put_bytes(
            storage_key=storage_key,
            data=validated.content,
            content_type=validated.content_type,
        )
        old_storage_key: str | None = None

        try:
            async with self._uow_factory() as uow:
                repo = self._catalogue_repo_factory(uow.session)
                audit_repo = self._audit_repo_factory(uow.session)

                detail = await repo.get_product_detail(
                    product_id, include_inactive=True, for_update=True
                )
                if detail is None:
                    raise NotFoundError("Product not found.", code="PRODUCT_NOT_FOUND")
                product, tax_category, inventory = detail

                old_asset: CatalogueMediaAssetModel | None = None
                if product.image_media_id is not None:
                    old_asset = await repo.get_media_asset_by_id(product.image_media_id)
                    if old_asset is not None:
                        old_storage_key = old_asset.storage_key

                before_state: dict[str, Any] = {
                    "image_url": product.image_url,
                    "image_media_id": (
                        str(product.image_media_id) if product.image_media_id else None
                    ),
                }

                asset = CatalogueMediaAssetModel(
                    id=uuid4(),
                    product_id=product.id,
                    storage_provider=stored.provider,
                    storage_key=stored.storage_key,
                    original_filename=validated.original_filename,
                    content_type=stored.content_type,
                    size_bytes=stored.size_bytes,
                    sha256_checksum=stored.sha256_checksum,
                    public_url=stored.public_url,
                    uploaded_by_user_id=actor_user_id,
                    created_at=now,
                )
                await repo.add_media_asset(asset)

                product.image_media_id = asset.id
                product.image_url = stored.public_url
                product.updated_at = now

                if old_asset is not None:
                    await repo.delete_media_asset(old_asset)

                await audit_repo.add_entry(
                    AuditLogModel(
                        id=uuid4(),
                        actor_user_id=actor_user_id,
                        actor_role=actor_role.value,
                        action="PRODUCT_IMAGE_UPLOADED",
                        entity_type="product",
                        entity_id=product.id,
                        before_state=before_state,
                        after_state={
                            "image_url": product.image_url,
                            "image_media_id": str(asset.id),
                            "storage_key": asset.storage_key,
                            "content_type": asset.content_type,
                            "size_bytes": asset.size_bytes,
                        },
                        ip_address=normalize_ip_for_inet(ip_address),
                        request_id=request_id[:64] if request_id else None,
                        created_at=now,
                    )
                )
                await uow.commit()
                response = _to_product_response(product, tax_category, inventory)
        except Exception:
            try:
                await self._media_storage.delete_object(stored.storage_key)
            except Exception as cleanup_exc:
                logger.warning(
                    "catalogue.media.compensation_delete_failed",
                    extra={
                        "storage_key": stored.storage_key,
                        "error_type": type(cleanup_exc).__name__,
                    },
                )
            raise

        if old_storage_key is not None and old_storage_key != stored.storage_key:
            try:
                await self._media_storage.delete_object(old_storage_key)
            except Exception as retire_exc:
                logger.warning(
                    "catalogue.media.retirement_delete_failed",
                    extra={
                        "storage_key": old_storage_key,
                        "error_type": type(retire_exc).__name__,
                    },
                )

        return response

    async def delete_product_image(
        self,
        product_id: UUID,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None,
        request_id: str | None,
    ) -> ProductResponse:
        """Detach a product image and remove any managed media metadata and binary."""
        now = self._clock()
        old_storage_key: str | None = None

        async with self._uow_factory() as uow:
            repo = self._catalogue_repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            detail = await repo.get_product_detail(
                product_id, include_inactive=True, for_update=True
            )
            if detail is None:
                raise NotFoundError("Product not found.", code="PRODUCT_NOT_FOUND")
            product, tax_category, inventory = detail

            old_asset: CatalogueMediaAssetModel | None = None
            if product.image_media_id is not None:
                old_asset = await repo.get_media_asset_by_id(product.image_media_id)
                if old_asset is not None:
                    old_storage_key = old_asset.storage_key

            before_state: dict[str, Any] = {
                "image_url": product.image_url,
                "image_media_id": (str(product.image_media_id) if product.image_media_id else None),
            }

            product.image_media_id = None
            product.image_url = None
            product.updated_at = now

            if old_asset is not None:
                await repo.delete_media_asset(old_asset)

            await audit_repo.add_entry(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="PRODUCT_IMAGE_DELETED",
                    entity_type="product",
                    entity_id=product.id,
                    before_state=before_state,
                    after_state={"image_url": None, "image_media_id": None},
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id[:64] if request_id else None,
                    created_at=now,
                )
            )
            await uow.commit()
            response = _to_product_response(product, tax_category, inventory)

        if old_storage_key is not None:
            try:
                await self._media_storage.delete_object(old_storage_key)
            except Exception as delete_exc:
                logger.warning(
                    "catalogue.media.retirement_delete_failed",
                    extra={
                        "storage_key": old_storage_key,
                        "error_type": type(delete_exc).__name__,
                    },
                )

        return response

    async def get_public_media(self, storage_key: str) -> tuple[bytes, str]:
        """Load public product media bytes verified against Postgres metadata."""
        safe_key = validate_storage_key(storage_key)
        async with self._uow_factory() as uow:
            repo = self._catalogue_repo_factory(uow.session)
            asset = await repo.get_media_asset_by_storage_key(safe_key)
            if asset is None:
                raise NotFoundError("Media asset not found.", code="MEDIA_NOT_FOUND")
            content_type = asset.content_type

        retrieved = await self._media_storage.get_bytes(safe_key)
        if retrieved is None:
            raise NotFoundError("Media object not found.", code="MEDIA_NOT_FOUND")
        return retrieved.content, content_type
