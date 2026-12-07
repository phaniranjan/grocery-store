from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Query, Request, Response, UploadFile, status

from app.modules.auth.dependencies import require_store_manager
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.catalogue.dependencies import get_catalogue_service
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
