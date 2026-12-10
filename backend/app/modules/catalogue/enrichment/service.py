"""Domain service orchestrating staged catalogue enrichment, optimistic review, and audits."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    ConflictError,
    ExternalServiceUnavailableError,
    NotFoundError,
    ValidationDomainError,
)
from app.core.security import UserRole
from app.core.uow import UnitOfWork
from app.modules.audit.models import AuditLogModel, normalize_ip_for_inet, truncate_request_id
from app.modules.audit.repository import AuditLogRepository, SqlAlchemyAuditLogRepository
from app.modules.catalogue.enrichment.barcode import barcodes_match, normalize_and_validate_barcode
from app.modules.catalogue.enrichment.media_ingestion import (
    ExternalImageDownloader,
    ValidatedExternalImage,
)
from app.modules.catalogue.enrichment.models_domain import (
    OFF_DATABASE_ATTRIBUTION,
    OFF_DATABASE_LICENSE,
    EnrichableFieldName,
    EnrichmentFieldReviewStatus,
    EnrichmentFieldValidationStatus,
    EnrichmentStatus,
    ExternalCatalogueProduct,
    MarketRelevance,
)
from app.modules.catalogue.enrichment.normalizer import (
    InternalProductSnapshot,
    build_enrichment_field_diffs,
)
from app.modules.catalogue.enrichment.orm_models import (
    CatalogueEnrichmentFieldModel,
    CatalogueEnrichmentModel,
)
from app.modules.catalogue.enrichment.provider import (
    CatalogueEnrichmentProvider,
    ProviderLookupOutcome,
)
from app.modules.catalogue.enrichment.repository import (
    CatalogueEnrichmentRepository,
    SqlAlchemyCatalogueEnrichmentRepository,
)
from app.modules.catalogue.enrichment.schemas import (
    CatalogueEnrichmentDetailResponse,
    CatalogueEnrichmentFieldResponse,
    CatalogueEnrichmentListQuery,
    CatalogueEnrichmentListResponse,
    CatalogueEnrichmentProductSummary,
    CatalogueEnrichmentSummaryResponse,
    EnrichmentFieldReviewDecision,
    ReviewEnrichmentRequest,
    TriggerEnrichmentRequest,
)
from app.modules.catalogue.models import CatalogueMediaAssetModel, ProductModel
from app.modules.catalogue.storage import (
    MediaStorageProvider,
    StoredMediaObject,
    generate_product_image_storage_key,
)

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _snapshot_from_product(product: ProductModel) -> InternalProductSnapshot:
    return InternalProductSnapshot(
        name=product.name,
        brand=product.brand,
        description=product.description,
        ingredients_text=product.ingredients_text,
        allergens=list(product.allergens),
        dietary_tags=list(product.dietary_tags),
        nutrition_info=product.nutrition_info,
        image_media_id=str(product.image_media_id) if product.image_media_id else None,
        image_url=product.image_url,
    )


def _compact_audit_value(value: Any) -> Any:
    if isinstance(value, str) and len(value) > 240:
        return f"{value[:237]}..."
    if isinstance(value, list):
        return value[:15]
    return value


def _serialize_normalized_payload(product: ExternalCatalogueProduct) -> dict[str, Any]:
    return {
        "provider": product.provider,
        "provider_product_id": product.provider_product_id,
        "barcode": product.barcode,
        "market_relevance": product.market_relevance.value,
        "sales_markets_tags": list(product.sales_markets_tags),
        "product_origin_tags": list(product.product_origin_tags),
        "fields": {
            field_name.value: {
                "validation_status": res.validation_status.value,
                "validation_errors": list(res.validation_errors),
                "has_value": res.value is not None,
            }
            for field_name, res in product.field_results.items()
        },
    }


def _compute_parent_status(fields: list[CatalogueEnrichmentFieldModel]) -> EnrichmentStatus:
    valid_fields = [
        f for f in fields if f.validation_status == EnrichmentFieldValidationStatus.VALID.value
    ]
    approved = sum(
        1 for f in valid_fields if f.review_status == EnrichmentFieldReviewStatus.APPROVED.value
    )
    rejected = sum(
        1 for f in valid_fields if f.review_status == EnrichmentFieldReviewStatus.REJECTED.value
    )
    pending = sum(
        1 for f in valid_fields if f.review_status == EnrichmentFieldReviewStatus.PENDING.value
    )

    if approved > 0 and pending == 0 and rejected == 0:
        return EnrichmentStatus.APPROVED
    if approved > 0 and (pending > 0 or rejected > 0):
        return EnrichmentStatus.PARTIALLY_APPROVED
    if approved == 0 and pending == 0:
        return EnrichmentStatus.REJECTED
    return EnrichmentStatus.PENDING


@dataclass(frozen=True, slots=True)
class _PreparedExternalImage:
    stored: StoredMediaObject
    validated: ValidatedExternalImage
    source_provider: str
    source_external_id: str


class CatalogueEnrichmentService:
    """Service coordinating external staging, optimistic field-level review, and retries."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        provider: CatalogueEnrichmentProvider,
        repo_factory: Callable[[AsyncSession], CatalogueEnrichmentRepository] = (
            SqlAlchemyCatalogueEnrichmentRepository
        ),
        audit_repo_factory: Callable[[AsyncSession], AuditLogRepository] = (
            SqlAlchemyAuditLogRepository
        ),
        media_storage: MediaStorageProvider | None = None,
        image_downloader: ExternalImageDownloader | None = None,
        allow_external_images: bool = False,
        snapshot_retention_days: int = 30,
        retry_lease_ttl: timedelta = timedelta(minutes=5),
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._provider = provider
        self._repo_factory = repo_factory
        self._audit_repo_factory = audit_repo_factory
        self._media_storage = media_storage
        self._image_downloader = image_downloader
        self._allow_external_images = allow_external_images
        self._snapshot_retention_days = snapshot_retention_days
        self._retry_lease_ttl = retry_lease_ttl
        self._clock = clock

    async def trigger_enrichment(
        self,
        payload: TriggerEnrichmentRequest,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None,
        request_id: str | None,
        idempotency_key: str | None = None,
    ) -> CatalogueEnrichmentDetailResponse:
        """Resolve an internal product by product_id/barcode, fetch OFF metadata, and stage."""
        clean_idem = idempotency_key.strip()[:128] if idempotency_key else None
        now = self._clock()

        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            if clean_idem:
                existing_idem = await repo.get_enrichment_by_idempotency_key(clean_idem)
                if existing_idem is not None:
                    return await self._load_detail(repo, existing_idem)

            target_product, effective_barcode = await self._resolve_target_product_and_barcode(
                repo,
                product_id=payload.product_id,
                requested_barcode=payload.barcode,
            )
            # Capture scalar ID inside UoW1 to avoid DetachedInstanceError after close.
            target_product_id = target_product.id

            if not payload.refresh:
                existing_rows, _ = await repo.list_enrichments(
                    status=EnrichmentStatus.PENDING.value,
                    provider=payload.provider,
                    product_id=target_product_id,
                    page=1,
                    page_size=1,
                )
                if existing_rows:
                    return await self._load_detail(repo, existing_rows[0][0])

        # External HTTP call executes strictly outside any open DB transaction.
        try:
            lookup_result = await self._provider.fetch_by_barcode(
                effective_barcode,
                actor_key=str(actor_user_id),
            )
        except ExternalServiceUnavailableError as exc:
            return await self._record_failed_staging(
                product_id=target_product_id,
                barcode=effective_barcode,
                provider_name=payload.provider,
                idempotency_key=clean_idem,
                error_code="PROVIDER_UNAVAILABLE",
                error_message=str(exc),
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                ip_address=ip_address,
                request_id=request_id,
                now=now,
            )

        if (
            lookup_result.outcome == ProviderLookupOutcome.NOT_FOUND
            or lookup_result.product is None
        ):
            raise NotFoundError(
                "Product barcode was not found in the external catalogue provider.",
                code="EXTERNAL_PRODUCT_NOT_FOUND",
            )

        external_product = lookup_result.product
        fetched_at = self._clock()
        expires_at = fetched_at + timedelta(days=self._snapshot_retention_days)

        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            if clean_idem:
                existing_idem = await repo.get_enrichment_by_idempotency_key(clean_idem)
                if existing_idem is not None:
                    return await self._load_detail(repo, existing_idem)

            locked_product = await repo.get_product_by_id(target_product_id, for_update=True)
            if locked_product is None:
                raise NotFoundError("Target product not found.", code="PRODUCT_NOT_FOUND")

            await repo.supersede_open_enrichments(
                provider=payload.provider,
                product_id=locked_product.id,
                barcode=effective_barcode,
                reviewed_at=fetched_at,
            )

            enrichment_id = uuid4()
            enrichment = CatalogueEnrichmentModel(
                id=enrichment_id,
                product_id=locked_product.id,
                idempotency_key=clean_idem,
                provider=external_product.provider,
                provider_product_id=external_product.provider_product_id,
                barcode=effective_barcode,
                market_relevance=external_product.market_relevance.value,
                sales_markets_tags=list(external_product.sales_markets_tags),
                source_countries_raw=external_product.source_countries_raw,
                product_origin_tags=list(external_product.product_origin_tags),
                manufacturing_places_raw=external_product.manufacturing_places_raw,
                database_license=external_product.database_license,
                database_attribution=external_product.database_attribution,
                normalized_payload=_serialize_normalized_payload(external_product),
                raw_snapshot=lookup_result.sanitized_raw_snapshot,
                raw_snapshot_expires_at=expires_at,
                raw_snapshot_purged_at=None,
                status=EnrichmentStatus.PENDING.value,
                last_error_code=None,
                last_error_message=None,
                retry_count=0,
                fetched_at=fetched_at,
                reviewed_at=None,
                reviewed_by_user_id=None,
                created_at=fetched_at,
                updated_at=fetched_at,
            )
            proposals = build_enrichment_field_diffs(
                external_product, _snapshot_from_product(locked_product)
            )
            field_models = [
                CatalogueEnrichmentFieldModel(
                    id=uuid4(),
                    enrichment_id=enrichment_id,
                    field_name=proposal.field_name.value,
                    existing_value=proposal.existing_value,
                    proposed_value=proposal.proposed_value,
                    validation_status=proposal.validation_status.value,
                    validation_errors=list(proposal.validation_errors),
                    review_status=proposal.review_status.value,
                    field_metadata=proposal.field_metadata,
                )
                for proposal in proposals
            ]
            try:
                await repo.add_enrichment(enrichment)
                await repo.add_enrichment_fields(field_models)
            except IntegrityError as exc:
                await uow.rollback()
                raise ConflictError(
                    "Concurrent staging conflict occurred for this product.",
                    code="ENRICHMENT_STAGING_CONFLICT",
                ) from exc

            await audit_repo.add_entry(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="CATALOGUE_ENRICHMENT_STAGED",
                    entity_type="catalogue_enrichment",
                    entity_id=enrichment_id,
                    before_state=None,
                    after_state={
                        "enrichment_id": str(enrichment_id),
                        "product_id": str(locked_product.id),
                        "provider": enrichment.provider,
                        "provider_product_id": enrichment.provider_product_id,
                        "barcode": enrichment.barcode,
                        "market_relevance": enrichment.market_relevance,
                        "status": enrichment.status,
                    },
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=truncate_request_id(request_id),
                    created_at=fetched_at,
                )
            )
            await uow.commit()
            return self._build_detail_response(enrichment, locked_product, field_models)

    async def list_enrichments(
        self, query: CatalogueEnrichmentListQuery
    ) -> CatalogueEnrichmentListResponse:
        """List staged enrichments with pagination and filter criteria."""
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            rows, total = await repo.list_enrichments(
                status=query.status.value if query.status else None,
                provider=query.provider,
                market_relevance=(query.market_relevance.value if query.market_relevance else None),
                product_id=query.product_id,
                search=query.search,
                page=query.page,
                page_size=query.page_size,
            )
            items: list[CatalogueEnrichmentSummaryResponse] = []
            for enrichment, product in rows:
                fields = await repo.list_fields_for_enrichment(enrichment.id)
                items.append(self._build_summary_response(enrichment, product, fields))

            return CatalogueEnrichmentListResponse(
                items=items,
                total=total,
                page=query.page,
                page_size=query.page_size,
            )

    async def get_enrichment_detail(self, enrichment_id: UUID) -> CatalogueEnrichmentDetailResponse:
        """Retrieve a single enrichment record with field-level proposals."""
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            enrichment = await repo.get_enrichment_by_id(enrichment_id)
            if enrichment is None:
                raise NotFoundError(
                    "Catalogue enrichment record not found.",
                    code="ENRICHMENT_NOT_FOUND",
                )
            return await self._load_detail(repo, enrichment)

    async def review_enrichment(
        self,
        enrichment_id: UUID,
        payload: ReviewEnrichmentRequest,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None,
        request_id: str | None,
    ) -> CatalogueEnrichmentDetailResponse:
        """Review selected enrichment fields with decoupled media I/O and optimistic locking."""
        image_spec: tuple[UUID, str, str, str, str | None, str | None] | None = None
        requests_image_approve = any(
            d.field_name == EnrichableFieldName.IMAGE and d.decision == "APPROVE"
            for d in payload.decisions
        )

        # Phase 1 (Tx1): validate review eligibility & image provenance cleanly before external I/O.
        if requests_image_approve:
            async with self._uow_factory() as uow:
                repo = self._repo_factory(uow.session)
                enrichment = await repo.get_enrichment_by_id(enrichment_id)
                if enrichment is None:
                    raise NotFoundError(
                        "Catalogue enrichment record not found.",
                        code="ENRICHMENT_NOT_FOUND",
                    )
                if enrichment.product_id is None:
                    raise ConflictError(
                        "Unlinked enrichment cannot be approved without an internal product.",
                        code="ENRICHMENT_PRODUCT_REQUIRED",
                    )
                if enrichment.status in {
                    EnrichmentStatus.FAILED.value,
                    EnrichmentStatus.SUPERSEDED.value,
                    EnrichmentStatus.RETRYING.value,
                }:
                    raise ConflictError(
                        f"Cannot review enrichment in '{enrichment.status}' status.",
                        code="INVALID_ENRICHMENT_STATE",
                    )

                product = await repo.get_product_by_id(enrichment.product_id)
                if product is None:
                    raise NotFoundError("Target product not found.", code="PRODUCT_NOT_FOUND")
                fields = await repo.list_fields_for_enrichment(enrichment_id)
                fields_by_name = {f.field_name: f for f in fields}

                decisions_precheck = self._validate_decisions(fields_by_name, payload.decisions)
                live_precheck = _snapshot_from_product(product).to_field_map()
                stale_precheck = [
                    row.field_name
                    for row, action in decisions_precheck
                    if action == "APPROVE"
                    and live_precheck[EnrichableFieldName(row.field_name)] != row.existing_value
                ]
                if stale_precheck:
                    raise ConflictError(
                        "Live product fields changed after enrichment staging; refresh enrichment "
                        "before approving.",
                        code="STALE_ENRICHMENT_DATA",
                        details=[{"stale_field": name} for name in sorted(stale_precheck)],
                    )

                for row, action in decisions_precheck:
                    if action == "APPROVE" and row.field_name == EnrichableFieldName.IMAGE.value:
                        if (
                            not self._allow_external_images
                            or self._image_downloader is None
                            or self._media_storage is None
                        ):
                            raise ValidationDomainError(
                                "External image ingestion is disabled by store configuration.",
                                code="EXTERNAL_IMAGE_INGESTION_DISABLED",
                            )
                        meta = row.field_metadata or {}
                        source_url = str(meta.get("source_url") or "").strip()
                        if not source_url and isinstance(row.proposed_value, dict):
                            source_url = str(row.proposed_value.get("source_url") or "").strip()
                        source_license = (
                            str(meta.get("source_license")).strip()
                            if meta.get("source_license")
                            else None
                        )
                        source_attribution = (
                            str(meta.get("source_attribution")).strip()
                            if meta.get("source_attribution")
                            else None
                        )
                        image_spec = (
                            product.id,
                            enrichment.provider,
                            enrichment.provider_product_id,
                            source_url,
                            source_license,
                            source_attribution,
                        )
                        break

        # Phase 2 (No DB transaction open): SSRF-checked download, magic-byte sniff, and upload.
        prepared_image: _PreparedExternalImage | None = None
        if image_spec is not None:
            assert self._image_downloader is not None
            assert self._media_storage is not None
            prod_id, src_provider, src_ext_id, src_url, src_lic, src_attr = image_spec
            downloaded = await self._image_downloader.download_and_validate(
                source_url=src_url,
                source_license=src_lic,
                source_attribution=src_attr,
            )
            storage_key = generate_product_image_storage_key(prod_id, downloaded.extension)
            stored = await self._media_storage.put_bytes(
                storage_key=storage_key,
                data=downloaded.content,
                content_type=downloaded.content_type,
            )
            prepared_image = _PreparedExternalImage(
                stored=stored,
                validated=downloaded,
                source_provider=src_provider,
                source_external_id=src_ext_id,
            )

        # Phase 3 (Tx2): lock rows, verify optimistic concurrency, commit, or compensate on fail.
        reviewed_at = self._clock()
        old_storage_key_to_retire: str | None = None
        try:
            async with self._uow_factory() as uow:
                repo = self._repo_factory(uow.session)
                audit_repo = self._audit_repo_factory(uow.session)

                enrichment = await repo.get_enrichment_by_id(enrichment_id)
                if enrichment is None:
                    raise NotFoundError(
                        "Catalogue enrichment record not found.",
                        code="ENRICHMENT_NOT_FOUND",
                    )
                if enrichment.product_id is None:
                    raise ConflictError(
                        "Unlinked enrichment cannot be approved without an internal product.",
                        code="ENRICHMENT_PRODUCT_REQUIRED",
                    )

                locked_product = await repo.get_product_by_id(
                    enrichment.product_id, for_update=True
                )
                locked_enrichment = await repo.get_enrichment_by_id(enrichment_id, for_update=True)
                if locked_enrichment is None:
                    raise NotFoundError(
                        "Catalogue enrichment record not found.",
                        code="ENRICHMENT_NOT_FOUND",
                    )
                if locked_product is None:
                    raise NotFoundError("Target product not found.", code="PRODUCT_NOT_FOUND")
                if locked_enrichment.status in {
                    EnrichmentStatus.FAILED.value,
                    EnrichmentStatus.SUPERSEDED.value,
                    EnrichmentStatus.RETRYING.value,
                }:
                    raise ConflictError(
                        f"Cannot review enrichment in '{locked_enrichment.status}' status.",
                        code="INVALID_ENRICHMENT_STATE",
                    )

                fields = await repo.list_fields_for_enrichment(enrichment_id, for_update=True)
                fields_by_name = {f.field_name: f for f in fields}
                decisions_to_apply = self._validate_decisions(fields_by_name, payload.decisions)

                if not decisions_to_apply:
                    if prepared_image is not None and self._media_storage is not None:
                        await self._compensate_uploaded_image(prepared_image.stored.storage_key)
                    return self._build_detail_response(locked_enrichment, locked_product, fields)

                # Optimistic concurrency guard inside Tx2 lock
                live_field_map = _snapshot_from_product(locked_product).to_field_map()
                stale_fields = [
                    field_row.field_name
                    for field_row, action in decisions_to_apply
                    if action == "APPROVE"
                    and live_field_map[EnrichableFieldName(field_row.field_name)]
                    != field_row.existing_value
                ]
                if stale_fields:
                    await uow.rollback()
                    raise ConflictError(
                        "Live product fields changed after enrichment staging; refresh enrichment "
                        "before approving.",
                        code="STALE_ENRICHMENT_DATA",
                        details=[
                            {"stale_field": field_name} for field_name in sorted(stale_fields)
                        ],
                    )

                field_audit_summaries: list[dict[str, Any]] = []
                applied_any = False

                for field_row, action in decisions_to_apply:
                    if action == "APPROVE":
                        if field_row.field_name == EnrichableFieldName.IMAGE.value:
                            if prepared_image is None:
                                raise ValidationDomainError(
                                    "External image ingestion is disabled by store configuration.",
                                    code="EXTERNAL_IMAGE_INGESTION_DISABLED",
                                )
                            old_asset = (
                                await repo.get_media_asset_by_id(locked_product.image_media_id)
                                if locked_product.image_media_id is not None
                                else None
                            )
                            new_asset = CatalogueMediaAssetModel(
                                id=uuid4(),
                                product_id=locked_product.id,
                                storage_provider=prepared_image.stored.provider,
                                storage_key=prepared_image.stored.storage_key,
                                original_filename=prepared_image.validated.original_filename,
                                content_type=prepared_image.stored.content_type,
                                size_bytes=prepared_image.stored.size_bytes,
                                sha256_checksum=prepared_image.stored.sha256_checksum,
                                public_url=prepared_image.stored.public_url,
                                uploaded_by_user_id=actor_user_id,
                                created_at=reviewed_at,
                                source_provider=prepared_image.source_provider,
                                source_external_id=prepared_image.source_external_id,
                                source_license=prepared_image.validated.source_license,
                                source_attribution=prepared_image.validated.source_attribution,
                                source_url=prepared_image.validated.source_url,
                            )
                            await repo.add_media_asset(new_asset)
                            locked_product.image_media_id = new_asset.id
                            locked_product.image_url = prepared_image.stored.public_url
                            if (
                                old_asset is not None
                                and old_asset.storage_key != new_asset.storage_key
                            ):
                                old_storage_key_to_retire = old_asset.storage_key
                                await repo.delete_media_asset(old_asset)
                            audit_after: Any = {
                                "media_asset_id": str(new_asset.id),
                                "source_license": new_asset.source_license,
                                "source_attribution": new_asset.source_attribution,
                                "sha256_checksum": new_asset.sha256_checksum,
                            }
                        else:
                            self._apply_non_image_field(
                                locked_product,
                                EnrichableFieldName(field_row.field_name),
                                field_row.proposed_value,
                            )
                            audit_after = _compact_audit_value(field_row.proposed_value)
                        field_row.review_status = EnrichmentFieldReviewStatus.APPROVED.value
                        field_row.applied_at = reviewed_at
                        applied_any = True
                    else:
                        field_row.review_status = EnrichmentFieldReviewStatus.REJECTED.value
                        audit_after = _compact_audit_value(field_row.existing_value)

                    field_row.reviewed_by_user_id = actor_user_id
                    field_row.reviewed_at = reviewed_at
                    field_audit_summaries.append(
                        {
                            "field_name": field_row.field_name,
                            "decision": action,
                            "before_value": _compact_audit_value(field_row.existing_value),
                            "after_value": audit_after,
                        }
                    )

                if applied_any:
                    locked_product.updated_at = reviewed_at

                previous_status = locked_enrichment.status
                locked_enrichment.status = _compute_parent_status(fields).value
                locked_enrichment.reviewed_at = reviewed_at
                locked_enrichment.reviewed_by_user_id = actor_user_id
                locked_enrichment.updated_at = reviewed_at

                await audit_repo.add_entry(
                    AuditLogModel(
                        id=uuid4(),
                        actor_user_id=actor_user_id,
                        actor_role=actor_role.value,
                        action="CATALOGUE_ENRICHMENT_REVIEWED",
                        entity_type="catalogue_enrichment",
                        entity_id=locked_enrichment.id,
                        before_state={"status": previous_status},
                        after_state={
                            "enrichment_id": str(locked_enrichment.id),
                            "product_id": str(locked_product.id),
                            "provider": locked_enrichment.provider,
                            "provider_product_id": locked_enrichment.provider_product_id,
                            "barcode": locked_enrichment.barcode,
                            "status": locked_enrichment.status,
                            "decisions": field_audit_summaries,
                        },
                        ip_address=normalize_ip_for_inet(ip_address),
                        request_id=truncate_request_id(request_id),
                        created_at=reviewed_at,
                    )
                )
                await uow.commit()
                response = self._build_detail_response(locked_enrichment, locked_product, fields)
        except Exception:
            if prepared_image is not None:
                await self._compensate_uploaded_image(prepared_image.stored.storage_key)
            raise

        if old_storage_key_to_retire and self._media_storage is not None:
            try:
                await self._media_storage.delete_object(old_storage_key_to_retire)
            except Exception:
                logger.warning(
                    "catalogue.enrichment.old_media_cleanup_failed",
                    extra={"storage_key": old_storage_key_to_retire},
                )

        return response

    async def _compensate_uploaded_image(self, storage_key: str) -> None:
        if self._media_storage is None:
            return
        try:
            await self._media_storage.delete_object(storage_key)
        except Exception:
            logger.warning(
                "catalogue.enrichment.compensation_delete_failed",
                extra={"storage_key": storage_key},
            )

    def _validate_decisions(
        self,
        fields_by_name: dict[str, CatalogueEnrichmentFieldModel],
        decisions: list[EnrichmentFieldReviewDecision],
    ) -> list[tuple[CatalogueEnrichmentFieldModel, str]]:
        decisions_to_apply: list[tuple[CatalogueEnrichmentFieldModel, str]] = []
        for decision in decisions:
            field_row = fields_by_name.get(decision.field_name.value)
            if field_row is None:
                raise ValidationDomainError(
                    f"Field '{decision.field_name.value}' is not present in enrichment.",
                    code="ENRICHMENT_FIELD_NOT_FOUND",
                )

            target_review = (
                EnrichmentFieldReviewStatus.APPROVED.value
                if decision.decision == "APPROVE"
                else EnrichmentFieldReviewStatus.REJECTED.value
            )
            if field_row.review_status == target_review:
                continue
            if field_row.review_status in {
                EnrichmentFieldReviewStatus.APPROVED.value,
                EnrichmentFieldReviewStatus.REJECTED.value,
            }:
                raise ConflictError(
                    f"Field '{field_row.field_name}' already has terminal decision "
                    f"'{field_row.review_status}'.",
                    code="CONFLICTING_FIELD_DECISION",
                )

            if decision.decision == "APPROVE":
                if field_row.validation_status != EnrichmentFieldValidationStatus.VALID.value:
                    raise ValidationDomainError(
                        f"Field '{field_row.field_name}' has validation status "
                        f"'{field_row.validation_status}' and cannot be approved.",
                        code="UNAPPROVABLE_ENRICHMENT_FIELD",
                    )
                if decision.field_name == EnrichableFieldName.IMAGE and (
                    not self._allow_external_images
                    or self._image_downloader is None
                    or self._media_storage is None
                ):
                    raise ValidationDomainError(
                        "External image ingestion is disabled by store configuration.",
                        code="EXTERNAL_IMAGE_INGESTION_DISABLED",
                    )

            decisions_to_apply.append((field_row, decision.decision))
        return decisions_to_apply

    async def reject_pending_enrichment(
        self,
        enrichment_id: UUID,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None,
        request_id: str | None,
    ) -> CatalogueEnrichmentDetailResponse:
        """Reject all remaining PENDING fields atomically and always log an audit entry."""
        reviewed_at = self._clock()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            locked_enrichment = await repo.get_enrichment_by_id(enrichment_id, for_update=True)
            if locked_enrichment is None:
                raise NotFoundError(
                    "Catalogue enrichment record not found.",
                    code="ENRICHMENT_NOT_FOUND",
                )
            if locked_enrichment.status in {
                EnrichmentStatus.FAILED.value,
                EnrichmentStatus.SUPERSEDED.value,
                EnrichmentStatus.RETRYING.value,
            }:
                raise ConflictError(
                    f"Cannot reject enrichment in '{locked_enrichment.status}' status.",
                    code="INVALID_ENRICHMENT_STATE",
                )

            fields = await repo.list_fields_for_enrichment(enrichment_id, for_update=True)
            product = (
                await repo.get_product_by_id(locked_enrichment.product_id)
                if locked_enrichment.product_id is not None
                else None
            )

            previous_status = locked_enrichment.status
            field_audit_summaries: list[dict[str, Any]] = []
            for field_row in fields:
                if field_row.review_status == EnrichmentFieldReviewStatus.PENDING.value:
                    field_row.review_status = EnrichmentFieldReviewStatus.REJECTED.value
                    field_row.reviewed_by_user_id = actor_user_id
                    field_row.reviewed_at = reviewed_at
                    field_audit_summaries.append(
                        {
                            "field_name": field_row.field_name,
                            "decision": "REJECT",
                            "before_value": _compact_audit_value(field_row.existing_value),
                            "after_value": _compact_audit_value(field_row.existing_value),
                        }
                    )

            next_status = _compute_parent_status(fields).value
            if not field_audit_summaries and next_status == previous_status:
                return self._build_detail_response(locked_enrichment, product, fields)

            locked_enrichment.status = next_status
            locked_enrichment.reviewed_at = reviewed_at
            locked_enrichment.reviewed_by_user_id = actor_user_id
            locked_enrichment.updated_at = reviewed_at

            await audit_repo.add_entry(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="CATALOGUE_ENRICHMENT_REVIEWED",
                    entity_type="catalogue_enrichment",
                    entity_id=locked_enrichment.id,
                    before_state={"status": previous_status},
                    after_state={
                        "enrichment_id": str(locked_enrichment.id),
                        "product_id": str(locked_enrichment.product_id)
                        if locked_enrichment.product_id is not None
                        else None,
                        "provider": locked_enrichment.provider,
                        "provider_product_id": locked_enrichment.provider_product_id,
                        "barcode": locked_enrichment.barcode,
                        "status": locked_enrichment.status,
                        "decisions": field_audit_summaries,
                    },
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=truncate_request_id(request_id),
                    created_at=reviewed_at,
                )
            )
            await uow.commit()
            return self._build_detail_response(locked_enrichment, product, fields)

    async def retry_enrichment(
        self,
        enrichment_id: UUID,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None,
        request_id: str | None,
    ) -> CatalogueEnrichmentDetailResponse:
        """Atomically claim a FAILED record (RETRYING) before querying the external provider."""
        claimed_at = self._clock()
        # Phase 1 (Tx1): serialize claim via FOR UPDATE so concurrent retries cannot duplicate work.
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)
            locked = await repo.get_enrichment_by_id(enrichment_id, for_update=True)
            if locked is None:
                raise NotFoundError(
                    "Catalogue enrichment record not found.",
                    code="ENRICHMENT_NOT_FOUND",
                )
            if locked.product_id is None:
                raise ConflictError(
                    "Unlinked failed enrichment cannot be retried.",
                    code="ENRICHMENT_PRODUCT_REQUIRED",
                )
            if locked.status == EnrichmentStatus.RETRYING.value:
                lease_expired = (
                    locked.retry_claimed_at is None
                    or (claimed_at - locked.retry_claimed_at) >= self._retry_lease_ttl
                )
                if not lease_expired:
                    raise ConflictError(
                        "An enrichment retry is already in progress for this record.",
                        code="ENRICHMENT_RETRY_IN_PROGRESS",
                    )
            elif locked.status != EnrichmentStatus.FAILED.value:
                raise ConflictError(
                    "Only FAILED enrichment records can be retried.",
                    code="ENRICHMENT_NOT_RETRYABLE",
                )

            previous_status = locked.status
            locked.status = EnrichmentStatus.RETRYING.value
            locked.retry_claimed_at = claimed_at
            locked.updated_at = claimed_at
            barcode = locked.barcode
            product_id = locked.product_id
            provider_name = locked.provider

            await audit_repo.add_entry(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="CATALOGUE_ENRICHMENT_RETRY_CLAIMED",
                    entity_type="catalogue_enrichment",
                    entity_id=locked.id,
                    before_state={"status": previous_status},
                    after_state={
                        "enrichment_id": str(locked.id),
                        "status": locked.status,
                        "retry_claimed_at": claimed_at.isoformat(),
                    },
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=truncate_request_id(request_id),
                    created_at=claimed_at,
                )
            )
            await uow.commit()

        # Phase 2 (External network I/O outside any DB transaction/lock)
        try:
            lookup_result = await self._provider.fetch_by_barcode(
                barcode,
                actor_key=str(actor_user_id),
            )
        except ExternalServiceUnavailableError as exc:
            return await self._release_retry_to_failed(
                enrichment_id=enrichment_id,
                claimed_at=claimed_at,
                error_code="PROVIDER_UNAVAILABLE",
                error_message=str(exc),
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                ip_address=ip_address,
                request_id=request_id,
            )
        except Exception as exc:
            await self._release_retry_to_failed(
                enrichment_id=enrichment_id,
                claimed_at=claimed_at,
                error_code=getattr(exc, "code", "RETRY_FAILED"),
                error_message=str(exc),
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                ip_address=ip_address,
                request_id=request_id,
            )
            raise

        if (
            lookup_result.outcome == ProviderLookupOutcome.NOT_FOUND
            or lookup_result.product is None
        ):
            await self._release_retry_to_failed(
                enrichment_id=enrichment_id,
                claimed_at=claimed_at,
                error_code="EXTERNAL_PRODUCT_NOT_FOUND",
                error_message="Product barcode was not found in the external catalogue provider.",
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                ip_address=ip_address,
                request_id=request_id,
            )
            raise NotFoundError(
                "Product barcode was not found in the external catalogue provider.",
                code="EXTERNAL_PRODUCT_NOT_FOUND",
            )

        external_product = lookup_result.product
        now = self._clock()
        expires_at = now + timedelta(days=self._snapshot_retention_days)

        # Phase 3 (Tx2): verify ownership claim matches and transition RETRYING -> PENDING
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)
            locked_product = await repo.get_product_by_id(product_id, for_update=True)
            locked = await repo.get_enrichment_by_id(enrichment_id, for_update=True)
            if locked is None:
                raise NotFoundError(
                    "Catalogue enrichment record not found.",
                    code="ENRICHMENT_NOT_FOUND",
                )
            if locked_product is None:
                raise NotFoundError("Target product not found.", code="PRODUCT_NOT_FOUND")
            if (
                locked.status != EnrichmentStatus.RETRYING.value
                or locked.retry_claimed_at != claimed_at
            ):
                raise ConflictError(
                    "Enrichment retry claim expired or was superseded.",
                    code="ENRICHMENT_RETRY_SUPERSEDED",
                )

            await repo.supersede_open_enrichments(
                provider=provider_name,
                product_id=locked_product.id,
                barcode=barcode,
                reviewed_at=now,
            )

            locked.provider_product_id = external_product.provider_product_id
            locked.market_relevance = external_product.market_relevance.value
            locked.sales_markets_tags = list(external_product.sales_markets_tags)
            locked.source_countries_raw = external_product.source_countries_raw
            locked.product_origin_tags = list(external_product.product_origin_tags)
            locked.manufacturing_places_raw = external_product.manufacturing_places_raw
            locked.database_license = external_product.database_license
            locked.database_attribution = external_product.database_attribution
            locked.normalized_payload = _serialize_normalized_payload(external_product)
            locked.raw_snapshot = lookup_result.sanitized_raw_snapshot
            locked.raw_snapshot_expires_at = expires_at
            locked.raw_snapshot_purged_at = None
            locked.status = EnrichmentStatus.PENDING.value
            locked.last_error_code = None
            locked.last_error_message = None
            locked.retry_count += 1
            locked.retry_claimed_at = None
            locked.fetched_at = now
            locked.updated_at = now

            proposals = build_enrichment_field_diffs(
                external_product, _snapshot_from_product(locked_product)
            )
            field_models = [
                CatalogueEnrichmentFieldModel(
                    id=uuid4(),
                    enrichment_id=locked.id,
                    field_name=proposal.field_name.value,
                    existing_value=proposal.existing_value,
                    proposed_value=proposal.proposed_value,
                    validation_status=proposal.validation_status.value,
                    validation_errors=list(proposal.validation_errors),
                    review_status=proposal.review_status.value,
                    field_metadata=proposal.field_metadata,
                )
                for proposal in proposals
            ]
            await repo.replace_enrichment_fields(locked.id, field_models)
            await audit_repo.add_entry(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="CATALOGUE_ENRICHMENT_RETRIED",
                    entity_type="catalogue_enrichment",
                    entity_id=locked.id,
                    before_state={"status": EnrichmentStatus.RETRYING.value},
                    after_state={
                        "enrichment_id": str(locked.id),
                        "retry_count": locked.retry_count,
                        "status": locked.status,
                    },
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=truncate_request_id(request_id),
                    created_at=now,
                )
            )
            await uow.commit()
            return self._build_detail_response(locked, locked_product, field_models)

    async def _release_retry_to_failed(
        self,
        *,
        enrichment_id: UUID,
        claimed_at: datetime,
        error_code: str,
        error_message: str,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None,
        request_id: str | None,
    ) -> CatalogueEnrichmentDetailResponse:
        now = self._clock()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)
            locked = await repo.get_enrichment_by_id(enrichment_id, for_update=True)
            if locked is None:
                raise NotFoundError(
                    "Catalogue enrichment record not found.",
                    code="ENRICHMENT_NOT_FOUND",
                )
            if (
                locked.status != EnrichmentStatus.RETRYING.value
                or locked.retry_claimed_at != claimed_at
            ):
                raise ConflictError(
                    "Enrichment retry claim expired or was superseded.",
                    code="ENRICHMENT_RETRY_SUPERSEDED",
                )
            locked.status = EnrichmentStatus.FAILED.value
            locked.retry_count += 1
            locked.retry_claimed_at = None
            locked.last_error_code = str(error_code)[:64]
            locked.last_error_message = error_message[:500]
            locked.fetched_at = now
            locked.updated_at = now
            await audit_repo.add_entry(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="CATALOGUE_ENRICHMENT_RETRY_FAILED",
                    entity_type="catalogue_enrichment",
                    entity_id=locked.id,
                    before_state={"status": EnrichmentStatus.RETRYING.value},
                    after_state={
                        "enrichment_id": str(locked.id),
                        "retry_count": locked.retry_count,
                        "status": locked.status,
                        "error_code": locked.last_error_code,
                    },
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=truncate_request_id(request_id),
                    created_at=now,
                )
            )
            await uow.commit()
            return await self._load_detail(repo, locked)

    async def _resolve_target_product_and_barcode(
        self,
        repo: CatalogueEnrichmentRepository,
        *,
        product_id: UUID | None,
        requested_barcode: str | None,
    ) -> tuple[ProductModel, str]:
        normalized_req = (
            normalize_and_validate_barcode(requested_barcode) if requested_barcode else None
        )

        if product_id is not None:
            product = await repo.get_product_by_id(product_id)
            if product is None:
                raise NotFoundError("Target product not found.", code="PRODUCT_NOT_FOUND")
            if product.barcode:
                product_norm = normalize_and_validate_barcode(product.barcode)
                if normalized_req is not None and not barcodes_match(
                    normalized_req.normalized, product_norm.normalized
                ):
                    raise ConflictError(
                        "Supplied barcode does not match the specified product's barcode.",
                        code="BARCODE_PRODUCT_MISMATCH",
                    )
                return product, (
                    normalized_req.normalized if normalized_req else product_norm.normalized
                )
            if normalized_req is None:
                raise ValidationDomainError(
                    "Target product has no barcode; supply a valid barcode.",
                    code="PRODUCT_BARCODE_MISSING",
                )
            return product, normalized_req.normalized

        assert normalized_req is not None
        matches = await repo.find_products_by_barcodes(normalized_req.lookup_candidates)
        if not matches:
            raise NotFoundError(
                "No internal product matched the supplied barcode.",
                code="PRODUCT_NOT_FOUND",
            )
        if len(matches) > 1:
            raise ConflictError(
                "Multiple internal products share this barcode; specify product_id.",
                code="AMBIGUOUS_BARCODE_MATCH",
                details=[{"product_id": str(m.id), "sku": m.sku} for m in matches],
            )
        return matches[0], normalized_req.normalized

    async def _record_failed_staging(
        self,
        *,
        product_id: UUID,
        barcode: str,
        provider_name: str,
        idempotency_key: str | None,
        error_code: str,
        error_message: str,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None,
        request_id: str | None,
        now: datetime,
    ) -> CatalogueEnrichmentDetailResponse:
        enrichment_id = uuid4()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)
            product = await repo.get_product_by_id(product_id)
            enrichment = CatalogueEnrichmentModel(
                id=enrichment_id,
                product_id=product_id,
                idempotency_key=idempotency_key,
                provider=provider_name,
                provider_product_id=barcode,
                barcode=barcode,
                market_relevance=MarketRelevance.UNKNOWN.value,
                sales_markets_tags=[],
                source_countries_raw=None,
                product_origin_tags=[],
                manufacturing_places_raw=None,
                database_license=OFF_DATABASE_LICENSE,
                database_attribution=OFF_DATABASE_ATTRIBUTION,
                normalized_payload=None,
                raw_snapshot=None,
                raw_snapshot_expires_at=now + timedelta(days=self._snapshot_retention_days),
                raw_snapshot_purged_at=now,
                status=EnrichmentStatus.FAILED.value,
                last_error_code=error_code,
                last_error_message=error_message[:500],
                retry_count=0,
                fetched_at=now,
                reviewed_at=None,
                reviewed_by_user_id=None,
                created_at=now,
                updated_at=now,
            )
            await repo.add_enrichment(enrichment)
            await audit_repo.add_entry(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="CATALOGUE_ENRICHMENT_FAILED",
                    entity_type="catalogue_enrichment",
                    entity_id=enrichment_id,
                    before_state=None,
                    after_state={
                        "enrichment_id": str(enrichment_id),
                        "product_id": str(product_id),
                        "barcode": barcode,
                        "error_code": error_code,
                    },
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=truncate_request_id(request_id),
                    created_at=now,
                )
            )
            await uow.commit()
            return self._build_detail_response(enrichment, product, [])

    @staticmethod
    def _apply_non_image_field(
        product: ProductModel,
        field_name: EnrichableFieldName,
        value: Any,
    ) -> None:
        if field_name == EnrichableFieldName.NAME:
            product.name = str(value)
        elif field_name == EnrichableFieldName.BRAND:
            product.brand = str(value) if value is not None else None
        elif field_name == EnrichableFieldName.DESCRIPTION:
            product.description = str(value) if value is not None else None
        elif field_name == EnrichableFieldName.INGREDIENTS_TEXT:
            product.ingredients_text = str(value) if value is not None else None
        elif field_name == EnrichableFieldName.ALLERGENS:
            product.allergens = list(value) if isinstance(value, list) else []
        elif field_name == EnrichableFieldName.DIETARY_TAGS:
            product.dietary_tags = list(value) if isinstance(value, list) else []
        elif field_name == EnrichableFieldName.NUTRITION_INFO:
            product.nutrition_info = dict(value) if isinstance(value, dict) else None

    async def _load_detail(
        self,
        repo: CatalogueEnrichmentRepository,
        enrichment: CatalogueEnrichmentModel,
    ) -> CatalogueEnrichmentDetailResponse:
        product = (
            await repo.get_product_by_id(enrichment.product_id)
            if enrichment.product_id is not None
            else None
        )
        fields = await repo.list_fields_for_enrichment(enrichment.id)
        return self._build_detail_response(enrichment, product, fields)

    @staticmethod
    def _build_summary_response(
        enrichment: CatalogueEnrichmentModel,
        product: ProductModel | None,
        fields: list[CatalogueEnrichmentFieldModel],
    ) -> CatalogueEnrichmentSummaryResponse:
        pending_count = sum(
            1 for f in fields if f.review_status == EnrichmentFieldReviewStatus.PENDING.value
        )
        approved_count = sum(
            1 for f in fields if f.review_status == EnrichmentFieldReviewStatus.APPROVED.value
        )
        rejected_count = sum(
            1 for f in fields if f.review_status == EnrichmentFieldReviewStatus.REJECTED.value
        )
        return CatalogueEnrichmentSummaryResponse(
            id=enrichment.id,
            product_id=enrichment.product_id,
            product=(
                CatalogueEnrichmentProductSummary.model_validate(product)
                if product is not None
                else None
            ),
            provider=enrichment.provider,
            provider_product_id=enrichment.provider_product_id,
            barcode=enrichment.barcode,
            market_relevance=MarketRelevance(enrichment.market_relevance),
            sales_markets_tags=list(enrichment.sales_markets_tags),
            source_countries_raw=enrichment.source_countries_raw,
            product_origin_tags=list(enrichment.product_origin_tags),
            manufacturing_places_raw=enrichment.manufacturing_places_raw,
            database_license=enrichment.database_license,
            database_attribution=enrichment.database_attribution,
            status=EnrichmentStatus(enrichment.status),
            last_error_code=enrichment.last_error_code,
            last_error_message=enrichment.last_error_message,
            retry_count=enrichment.retry_count,
            fetched_at=enrichment.fetched_at,
            reviewed_at=enrichment.reviewed_at,
            reviewed_by_user_id=enrichment.reviewed_by_user_id,
            created_at=enrichment.created_at,
            updated_at=enrichment.updated_at,
            pending_field_count=pending_count,
            approved_field_count=approved_count,
            rejected_field_count=rejected_count,
        )

    @classmethod
    def _build_detail_response(
        cls,
        enrichment: CatalogueEnrichmentModel,
        product: ProductModel | None,
        fields: list[CatalogueEnrichmentFieldModel],
    ) -> CatalogueEnrichmentDetailResponse:
        summary = cls._build_summary_response(enrichment, product, fields)
        return CatalogueEnrichmentDetailResponse(
            **summary.model_dump(),
            fields=[
                CatalogueEnrichmentFieldResponse(
                    id=f.id,
                    field_name=EnrichableFieldName(f.field_name),
                    existing_value=f.existing_value,
                    proposed_value=f.proposed_value,
                    validation_status=EnrichmentFieldValidationStatus(f.validation_status),
                    validation_errors=list(f.validation_errors),
                    review_status=EnrichmentFieldReviewStatus(f.review_status),
                    field_metadata=f.field_metadata,
                    reviewed_by_user_id=f.reviewed_by_user_id,
                    reviewed_at=f.reviewed_at,
                    applied_at=f.applied_at,
                )
                for f in fields
            ],
        )
