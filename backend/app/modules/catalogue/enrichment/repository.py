"""Repository protocol and SQLAlchemy implementation for catalogue enrichment staging."""

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from sqlalchemy import func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalogue.enrichment.orm_models import (
    CatalogueEnrichmentFieldModel,
    CatalogueEnrichmentModel,
)
from app.modules.catalogue.models import (
    CatalogueMediaAssetModel,
    CatalogueMediaScanCheckpointModel,
    ProductModel,
)


class CatalogueEnrichmentRepository(Protocol):
    """Data-access contract for staged external enrichments without independent commits."""

    async def get_product_by_id(
        self, product_id: UUID, *, for_update: bool = False
    ) -> ProductModel | None: ...

    async def find_products_by_barcodes(self, candidates: Sequence[str]) -> list[ProductModel]: ...

    async def get_enrichment_by_idempotency_key(
        self, idempotency_key: str
    ) -> CatalogueEnrichmentModel | None: ...

    async def get_enrichment_by_id(
        self, enrichment_id: UUID, *, for_update: bool = False
    ) -> CatalogueEnrichmentModel | None: ...

    async def list_fields_for_enrichment(
        self, enrichment_id: UUID, *, for_update: bool = False
    ) -> list[CatalogueEnrichmentFieldModel]: ...

    async def supersede_open_enrichments(
        self,
        *,
        provider: str,
        product_id: UUID | None,
        barcode: str,
        reviewed_at: datetime,
    ) -> list[CatalogueEnrichmentModel]: ...

    async def add_enrichment(self, enrichment: CatalogueEnrichmentModel) -> None: ...

    async def add_enrichment_fields(
        self, fields: Sequence[CatalogueEnrichmentFieldModel]
    ) -> None: ...

    async def replace_enrichment_fields(
        self,
        enrichment_id: UUID,
        fields: Sequence[CatalogueEnrichmentFieldModel],
    ) -> None: ...

    async def list_enrichments(
        self,
        *,
        status: str | None = None,
        provider: str | None = None,
        market_relevance: str | None = None,
        product_id: UUID | None = None,
        search: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[tuple[CatalogueEnrichmentModel, ProductModel | None]], int]: ...

    async def get_media_asset_by_id(self, media_id: UUID) -> CatalogueMediaAssetModel | None: ...

    async def add_media_asset(self, asset: CatalogueMediaAssetModel) -> None: ...

    async def delete_media_asset(self, asset: CatalogueMediaAssetModel) -> None: ...

    async def purge_expired_raw_snapshots(self, *, cutoff: datetime, batch_size: int) -> int: ...

    async def filter_existing_media_storage_keys(self, keys: Sequence[str]) -> set[str]: ...


class SqlAlchemyCatalogueEnrichmentRepository:
    """Async SQLAlchemy repository for catalogue enrichments and retention cleanup."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_product_by_id(
        self, product_id: UUID, *, for_update: bool = False
    ) -> ProductModel | None:
        stmt = select(ProductModel).where(ProductModel.id == product_id)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._session.scalars(stmt)).first()

    async def find_products_by_barcodes(self, candidates: Sequence[str]) -> list[ProductModel]:
        unique_candidates = [c for c in dict.fromkeys(candidates) if c]
        if not unique_candidates:
            return []
        stmt = (
            select(ProductModel)
            .where(ProductModel.barcode.in_(unique_candidates))
            .order_by(ProductModel.created_at.asc(), ProductModel.id.asc())
        )
        return list((await self._session.scalars(stmt)).all())

    async def get_enrichment_by_idempotency_key(
        self, idempotency_key: str
    ) -> CatalogueEnrichmentModel | None:
        stmt = select(CatalogueEnrichmentModel).where(
            CatalogueEnrichmentModel.idempotency_key == idempotency_key
        )
        return (await self._session.scalars(stmt)).first()

    async def get_enrichment_by_id(
        self, enrichment_id: UUID, *, for_update: bool = False
    ) -> CatalogueEnrichmentModel | None:
        stmt = select(CatalogueEnrichmentModel).where(CatalogueEnrichmentModel.id == enrichment_id)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._session.scalars(stmt)).first()

    async def list_fields_for_enrichment(
        self, enrichment_id: UUID, *, for_update: bool = False
    ) -> list[CatalogueEnrichmentFieldModel]:
        stmt = (
            select(CatalogueEnrichmentFieldModel)
            .where(CatalogueEnrichmentFieldModel.enrichment_id == enrichment_id)
            .order_by(CatalogueEnrichmentFieldModel.field_name.asc())
        )
        if for_update:
            stmt = stmt.with_for_update()
        return list((await self._session.scalars(stmt)).all())

    async def supersede_open_enrichments(
        self,
        *,
        provider: str,
        product_id: UUID | None,
        barcode: str,
        reviewed_at: datetime,
    ) -> list[CatalogueEnrichmentModel]:
        stmt = select(CatalogueEnrichmentModel).where(
            CatalogueEnrichmentModel.provider == provider,
            CatalogueEnrichmentModel.status.in_(("PENDING", "PARTIALLY_APPROVED")),
        )
        if product_id is not None:
            stmt = stmt.where(CatalogueEnrichmentModel.product_id == product_id)
        else:
            stmt = stmt.where(
                CatalogueEnrichmentModel.product_id.is_(None),
                CatalogueEnrichmentModel.barcode == barcode,
            )
        stmt = stmt.with_for_update()
        existing = list((await self._session.scalars(stmt)).all())
        for row in existing:
            row.status = "SUPERSEDED"
            row.reviewed_at = reviewed_at
        return existing

    async def add_enrichment(self, enrichment: CatalogueEnrichmentModel) -> None:
        self._session.add(enrichment)
        await self._session.flush()

    async def add_enrichment_fields(self, fields: Sequence[CatalogueEnrichmentFieldModel]) -> None:
        self._session.add_all(list(fields))
        await self._session.flush()

    async def replace_enrichment_fields(
        self,
        enrichment_id: UUID,
        fields: Sequence[CatalogueEnrichmentFieldModel],
    ) -> None:
        existing = await self.list_fields_for_enrichment(enrichment_id, for_update=True)
        for row in existing:
            await self._session.delete(row)
        await self._session.flush()
        self._session.add_all(list(fields))
        await self._session.flush()

    async def list_enrichments(
        self,
        *,
        status: str | None = None,
        provider: str | None = None,
        market_relevance: str | None = None,
        product_id: UUID | None = None,
        search: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[tuple[CatalogueEnrichmentModel, ProductModel | None]], int]:
        base = select(CatalogueEnrichmentModel, ProductModel).outerjoin(
            ProductModel, CatalogueEnrichmentModel.product_id == ProductModel.id
        )
        count_stmt = (
            select(func.count(CatalogueEnrichmentModel.id))
            .select_from(CatalogueEnrichmentModel)
            .outerjoin(ProductModel, CatalogueEnrichmentModel.product_id == ProductModel.id)
        )

        filters = []
        if status:
            filters.append(CatalogueEnrichmentModel.status == status)
        if provider:
            filters.append(CatalogueEnrichmentModel.provider == provider)
        if market_relevance:
            filters.append(CatalogueEnrichmentModel.market_relevance == market_relevance)
        if product_id is not None:
            filters.append(CatalogueEnrichmentModel.product_id == product_id)
        if search and search.strip():
            term = f"%{search.strip()}%"
            filters.append(
                or_(
                    CatalogueEnrichmentModel.barcode.ilike(term),
                    CatalogueEnrichmentModel.provider_product_id.ilike(term),
                    ProductModel.name.ilike(term),
                    ProductModel.sku.ilike(term),
                )
            )

        for cond in filters:
            base = base.where(cond)
            count_stmt = count_stmt.where(cond)

        total = int(await self._session.scalar(count_stmt) or 0)
        offset = (page - 1) * page_size
        rows = (
            await self._session.execute(
                base.order_by(
                    CatalogueEnrichmentModel.fetched_at.desc(),
                    CatalogueEnrichmentModel.id.desc(),
                )
                .offset(offset)
                .limit(page_size)
            )
        ).all()
        return [(row[0], row[1]) for row in rows], total

    async def get_media_asset_by_id(self, media_id: UUID) -> CatalogueMediaAssetModel | None:
        return (
            await self._session.scalars(
                select(CatalogueMediaAssetModel).where(CatalogueMediaAssetModel.id == media_id)
            )
        ).first()

    async def add_media_asset(self, asset: CatalogueMediaAssetModel) -> None:
        self._session.add(asset)
        await self._session.flush()

    async def delete_media_asset(self, asset: CatalogueMediaAssetModel) -> None:
        await self._session.delete(asset)
        await self._session.flush()

    async def purge_expired_raw_snapshots(self, *, cutoff: datetime, batch_size: int) -> int:
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1.")
        candidate_ids = (
            await self._session.scalars(
                select(CatalogueEnrichmentModel.id)
                .where(
                    CatalogueEnrichmentModel.raw_snapshot.is_not(None),
                    CatalogueEnrichmentModel.raw_snapshot_expires_at <= cutoff,
                )
                .order_by(CatalogueEnrichmentModel.raw_snapshot_expires_at.asc())
                .limit(batch_size)
            )
        ).all()
        if not candidate_ids:
            return 0
        await self._session.execute(
            update(CatalogueEnrichmentModel)
            .where(CatalogueEnrichmentModel.id.in_(candidate_ids))
            .values(raw_snapshot=None, raw_snapshot_purged_at=cutoff)
        )
        return len(candidate_ids)

    async def filter_existing_media_storage_keys(self, keys: Sequence[str]) -> set[str]:
        unique_keys = [k for k in dict.fromkeys(keys) if k]
        if not unique_keys:
            return set()
        rows = (
            await self._session.scalars(
                select(CatalogueMediaAssetModel.storage_key).where(
                    CatalogueMediaAssetModel.storage_key.in_(unique_keys)
                )
            )
        ).all()
        return set(rows)

    async def list_media_assets_older_than(
        self,
        *,
        created_before: datetime,
        limit: int = 200,
        after_created_at: datetime | None = None,
        after_id: UUID | None = None,
    ) -> list[CatalogueMediaAssetModel]:
        if limit < 1:
            return []
        stmt = select(CatalogueMediaAssetModel).where(
            CatalogueMediaAssetModel.created_at <= created_before
        )
        if after_created_at is not None and after_id is not None:
            stmt = stmt.where(
                tuple_(CatalogueMediaAssetModel.created_at, CatalogueMediaAssetModel.id)
                > (after_created_at, after_id)
            )
        stmt = stmt.order_by(
            CatalogueMediaAssetModel.created_at.asc(), CatalogueMediaAssetModel.id.asc()
        ).limit(limit)
        return list((await self._session.scalars(stmt)).all())

    async def get_media_scan_checkpoint(
        self, scan_name: str, *, for_update: bool = False
    ) -> CatalogueMediaScanCheckpointModel | None:
        stmt = select(CatalogueMediaScanCheckpointModel).where(
            CatalogueMediaScanCheckpointModel.scan_name == scan_name
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._session.scalars(stmt)).first()

    async def upsert_media_scan_checkpoint(
        self,
        *,
        scan_name: str,
        scope_key: str,
        cursor_after_key: str | None,
        cursor_created_at: datetime | None,
        cursor_asset_id: UUID | None,
        updated_at: datetime,
    ) -> None:
        stmt = (
            pg_insert(CatalogueMediaScanCheckpointModel)
            .values(
                scan_name=scan_name,
                scope_key=scope_key,
                cursor_after_key=cursor_after_key,
                cursor_created_at=cursor_created_at,
                cursor_asset_id=cursor_asset_id,
                updated_at=updated_at,
            )
            .on_conflict_do_update(
                index_elements=[CatalogueMediaScanCheckpointModel.scan_name],
                set_={
                    "scope_key": scope_key,
                    "cursor_after_key": cursor_after_key,
                    "cursor_created_at": cursor_created_at,
                    "cursor_asset_id": cursor_asset_id,
                    "updated_at": updated_at,
                },
            )
        )
        await self._session.execute(stmt)
