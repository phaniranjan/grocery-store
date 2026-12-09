from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Header, Query, Request, Response, UploadFile, status

from app.modules.auth.dependencies import require_store_manager
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.catalogue.dependencies import get_catalogue_service
from app.modules.catalogue.enrichment.dependencies import get_catalogue_enrichment_service
from app.modules.catalogue.enrichment.models_domain import EnrichmentStatus, MarketRelevance
from app.modules.catalogue.enrichment.schemas import (
    CatalogueEnrichmentDetailResponse,
    CatalogueEnrichmentListQuery,
    CatalogueEnrichmentListResponse,
    ReviewEnrichmentRequest,
    TriggerEnrichmentRequest,
)
from app.modules.catalogue.enrichment.service import CatalogueEnrichmentService
from app.modules.catalogue.schemas import (
    CategoryCreateRequest,
    CategoryResponse,
    CategoryTreeNodeResponse,
    CategoryUpdateRequest,
    ProductCreateRequest,
    ProductListQuery,
    ProductListResponse,
    ProductResponse,
    ProductSortOrder,
    ProductUpdateRequest,
)
from app.modules.catalogue.service import CatalogueService

public_router = APIRouter(prefix="/api/v1", tags=["catalogue"])
admin_router = APIRouter(prefix="/api/v1/admin", tags=["admin-catalogue"])


def _extract_request_context(request: Request) -> tuple[str | None, str | None]:
    ip_address = request.client.host if request.client is not None else None
    request_id = getattr(request.state, "request_id", None) or request.headers.get("X-Request-ID")
    return ip_address, request_id


@public_router.get(
    "/categories",
    response_model=list[CategoryTreeNodeResponse],
    status_code=status.HTTP_200_OK,
    summary="List active 2-level storefront category tree",
)
async def list_categories(
    catalogue_service: Annotated[CatalogueService, Depends(get_catalogue_service)],
) -> list[CategoryTreeNodeResponse]:
    return await catalogue_service.list_category_tree()


@public_router.get(
    "/products",
    response_model=ProductListResponse,
    status_code=status.HTTP_200_OK,
    summary="Search and filter active storefront products",
)
async def list_products(
    catalogue_service: Annotated[CatalogueService, Depends(get_catalogue_service)],
    q: Annotated[str | None, Query(max_length=200)] = None,
    category_id: Annotated[UUID | None, Query()] = None,
    dietary: Annotated[list[str] | None, Query()] = None,
    in_stock_only: Annotated[bool, Query()] = False,
    sort: Annotated[ProductSortOrder, Query()] = ProductSortOrder.RELEVANCE,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ProductListResponse:
    query = ProductListQuery(
        q=q,
        category_id=category_id,
        dietary=dietary or [],
        in_stock_only=in_stock_only,
        sort=sort,
        limit=limit,
        offset=offset,
    )
    return await catalogue_service.list_public_products(query)


@public_router.get(
    "/products/{product_id}",
    response_model=ProductResponse,
    status_code=status.HTTP_200_OK,
    summary="Get active product details, tax badge, and stock availability",
)
async def get_product(
    product_id: UUID,
    catalogue_service: Annotated[CatalogueService, Depends(get_catalogue_service)],
) -> ProductResponse:
    return await catalogue_service.get_public_product(product_id)


@public_router.get(
    "/media/{storage_key:path}",
    status_code=status.HTTP_200_OK,
    summary="Stream uploaded product media binary from storage provider",
)
async def get_public_media(
    storage_key: str,
    catalogue_service: Annotated[CatalogueService, Depends(get_catalogue_service)],
) -> Response:
    content, content_type = await catalogue_service.get_public_media(storage_key)
    return Response(
        content=content,
        media_type=content_type,
        headers={
            "Cache-Control": "public, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        },
    )


@admin_router.get(
    "/categories",
    response_model=list[CategoryTreeNodeResponse],
    status_code=status.HTTP_200_OK,
    summary="List all 2-level categories including inactive entries for admin management",
)
async def list_admin_categories(
    _: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    catalogue_service: Annotated[CatalogueService, Depends(get_catalogue_service)],
) -> list[CategoryTreeNodeResponse]:
    return await catalogue_service.list_admin_category_tree()


@admin_router.post(
    "/categories",
    response_model=CategoryResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a product category or sub-category",
)
async def create_category(
    request: Request,
    payload: CategoryCreateRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    catalogue_service: Annotated[CatalogueService, Depends(get_catalogue_service)],
) -> CategoryResponse:
    ip_address, request_id = _extract_request_context(request)
    return await catalogue_service.create_category(
        payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )


@admin_router.patch(
    "/categories/{category_id}",
    response_model=CategoryResponse,
    status_code=status.HTTP_200_OK,
    summary="Update a product category",
)
async def update_category(
    request: Request,
    category_id: UUID,
    payload: CategoryUpdateRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    catalogue_service: Annotated[CatalogueService, Depends(get_catalogue_service)],
) -> CategoryResponse:
    ip_address, request_id = _extract_request_context(request)
    return await catalogue_service.update_category(
        category_id,
        payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )


@admin_router.delete(
    "/categories/{category_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete an empty category",
)
async def delete_category(
    request: Request,
    category_id: UUID,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    catalogue_service: Annotated[CatalogueService, Depends(get_catalogue_service)],
) -> None:
    ip_address, request_id = _extract_request_context(request)
    await catalogue_service.delete_category(
        category_id,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )


@admin_router.get(
    "/products",
    response_model=ProductListResponse,
    status_code=status.HTTP_200_OK,
    summary="List and filter all products (active and inactive) for store administration",
)
async def list_admin_products(
    _: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    catalogue_service: Annotated[CatalogueService, Depends(get_catalogue_service)],
    q: Annotated[str | None, Query(max_length=200)] = None,
    category_id: Annotated[UUID | None, Query()] = None,
    tax_category_id: Annotated[UUID | None, Query()] = None,
    is_active: Annotated[bool | None, Query()] = None,
    in_stock_only: Annotated[bool, Query()] = False,
    sort: Annotated[ProductSortOrder, Query()] = ProductSortOrder.NAME_ASC,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ProductListResponse:
    query = ProductListQuery(
        q=q,
        category_id=category_id,
        dietary=[],
        in_stock_only=in_stock_only,
        sort=sort,
        limit=limit,
        offset=offset,
    )
    return await catalogue_service.list_admin_products(
        query,
        is_active=is_active,
        tax_category_id=tax_category_id,
    )


@admin_router.post(
    "/products",
    response_model=ProductResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a product and its initial inventory item",
)
async def create_product(
    request: Request,
    payload: ProductCreateRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    catalogue_service: Annotated[CatalogueService, Depends(get_catalogue_service)],
) -> ProductResponse:
    ip_address, request_id = _extract_request_context(request)
    return await catalogue_service.create_product(
        payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )


@admin_router.patch(
    "/products/{product_id}",
    response_model=ProductResponse,
    status_code=status.HTTP_200_OK,
    summary="Update product metadata or active status",
)
async def update_product(
    request: Request,
    product_id: UUID,
    payload: ProductUpdateRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    catalogue_service: Annotated[CatalogueService, Depends(get_catalogue_service)],
) -> ProductResponse:
    ip_address, request_id = _extract_request_context(request)
    return await catalogue_service.update_product(
        product_id,
        payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )


@admin_router.post(
    "/products/{product_id}/image",
    response_model=ProductResponse,
    status_code=status.HTTP_200_OK,
    summary="Upload or replace a product image in backend media storage",
)
async def upload_product_image(
    request: Request,
    product_id: UUID,
    file: Annotated[UploadFile, File(...)],
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    catalogue_service: Annotated[CatalogueService, Depends(get_catalogue_service)],
) -> ProductResponse:
    ip_address, request_id = _extract_request_context(request)
    settings = getattr(request.app.state, "settings", None)
    max_bytes = (
        getattr(settings, "media_max_upload_bytes", 5 * 1024 * 1024)
        if settings is not None
        else 5 * 1024 * 1024
    )
    raw_bytes = await file.read(max_bytes + 1)
    await file.close()

    return await catalogue_service.upload_product_image(
        product_id,
        content=raw_bytes,
        filename=file.filename,
        declared_content_type=file.content_type,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )


@admin_router.delete(
    "/products/{product_id}/image",
    response_model=ProductResponse,
    status_code=status.HTTP_200_OK,
    summary="Delete a product image and detach any managed media metadata",
)
async def delete_product_image(
    request: Request,
    product_id: UUID,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    catalogue_service: Annotated[CatalogueService, Depends(get_catalogue_service)],
) -> ProductResponse:
    ip_address, request_id = _extract_request_context(request)
    return await catalogue_service.delete_product_image(
        product_id,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )


@admin_router.post(
    "/catalogue/enrichments",
    response_model=CatalogueEnrichmentDetailResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Fetch external product metadata and stage field-level enrichment proposals",
)
async def trigger_catalogue_enrichment(
    request: Request,
    payload: TriggerEnrichmentRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    enrichment_service: Annotated[
        CatalogueEnrichmentService, Depends(get_catalogue_enrichment_service)
    ],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> CatalogueEnrichmentDetailResponse:
    ip_address, request_id = _extract_request_context(request)
    return await enrichment_service.trigger_enrichment(
        payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
        idempotency_key=idempotency_key,
    )


@admin_router.get(
    "/catalogue/enrichments",
    response_model=CatalogueEnrichmentListResponse,
    status_code=status.HTTP_200_OK,
    summary="List paginated catalogue enrichment records",
)
async def list_catalogue_enrichments(
    _current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    enrichment_service: Annotated[
        CatalogueEnrichmentService, Depends(get_catalogue_enrichment_service)
    ],
    status_filter: Annotated[EnrichmentStatus | None, Query(alias="status")] = None,
    provider: Annotated[str | None, Query(max_length=64)] = None,
    market_relevance: Annotated[MarketRelevance | None, Query()] = None,
    product_id: Annotated[UUID | None, Query()] = None,
    search: Annotated[str | None, Query(max_length=120)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> CatalogueEnrichmentListResponse:
    query = CatalogueEnrichmentListQuery(
        status=status_filter,
        provider=provider,
        market_relevance=market_relevance,
        product_id=product_id,
        search=search,
        page=page,
        page_size=page_size,
    )
    return await enrichment_service.list_enrichments(query)


@admin_router.get(
    "/catalogue/enrichments/{enrichment_id}",
    response_model=CatalogueEnrichmentDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve a staged enrichment record with field-level comparison details",
)
async def get_catalogue_enrichment_detail(
    enrichment_id: UUID,
    _current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    enrichment_service: Annotated[
        CatalogueEnrichmentService, Depends(get_catalogue_enrichment_service)
    ],
) -> CatalogueEnrichmentDetailResponse:
    return await enrichment_service.get_enrichment_detail(enrichment_id)


@admin_router.post(
    "/catalogue/enrichments/{enrichment_id}/review",
    response_model=CatalogueEnrichmentDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Approve or reject individual staged enrichment fields transactionally",
)
async def review_catalogue_enrichment(
    request: Request,
    enrichment_id: UUID,
    payload: ReviewEnrichmentRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    enrichment_service: Annotated[
        CatalogueEnrichmentService, Depends(get_catalogue_enrichment_service)
    ],
) -> CatalogueEnrichmentDetailResponse:
    ip_address, request_id = _extract_request_context(request)
    return await enrichment_service.review_enrichment(
        enrichment_id,
        payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )


@admin_router.post(
    "/catalogue/enrichments/{enrichment_id}/reject",
    response_model=CatalogueEnrichmentDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Reject all remaining pending fields on a staged enrichment record",
)
async def reject_pending_catalogue_enrichment(
    request: Request,
    enrichment_id: UUID,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    enrichment_service: Annotated[
        CatalogueEnrichmentService, Depends(get_catalogue_enrichment_service)
    ],
) -> CatalogueEnrichmentDetailResponse:
    ip_address, request_id = _extract_request_context(request)
    return await enrichment_service.reject_pending_enrichment(
        enrichment_id,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )


@admin_router.post(
    "/catalogue/enrichments/{enrichment_id}/retry",
    response_model=CatalogueEnrichmentDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Retry a failed external catalogue enrichment lookup",
)
async def retry_catalogue_enrichment(
    request: Request,
    enrichment_id: UUID,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    enrichment_service: Annotated[
        CatalogueEnrichmentService, Depends(get_catalogue_enrichment_service)
    ],
) -> CatalogueEnrichmentDetailResponse:
    ip_address, request_id = _extract_request_context(request)
    return await enrichment_service.retry_enrichment(
        enrichment_id,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )
