import asyncio
import hmac
import logging
from datetime import UTC, datetime
from typing import Any, cast

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.config import Settings
from app.core.metrics import MetricsRegistry
from app.core.uow import SqlAlchemyUnitOfWork
from app.db import check_database_connectivity
from app.modules.catalogue.storage import MediaStorageProvider
from app.modules.catalogue.storage_factory import validate_storage_capabilities
from app.modules.notifications.repository import SqlAlchemyOutboxRepository
from app.modules.notifications.schemas import WorkerLifecycleState
from app.worker import WorkerHealthEvaluation, evaluate_worker_health

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/health", tags=["health"])
metrics_router = APIRouter(tags=["observability"])


def _utc_now() -> datetime:
    return datetime.now(UTC)


@router.get("/live", status_code=status.HTTP_200_OK)
async def liveness() -> dict[str, str]:
    """Liveness probe independent of external dependencies."""
    return {"status": "ok"}


@router.get("/ready")
async def readiness(request: Request) -> JSONResponse:
    """Readiness probe verifying PostgreSQL connectivity and required storage configuration."""
    engine = cast(AsyncEngine | None, getattr(request.app.state, "db_engine", None))
    db_ok = False
    if engine is not None:
        try:
            db_ok = await asyncio.wait_for(check_database_connectivity(engine), timeout=2.0)
        except TimeoutError:
            db_ok = False
    if not db_ok:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "unready", "database": "unavailable"},
        )

    settings = cast(Settings | None, getattr(request.app.state, "settings", None))
    storage = cast(MediaStorageProvider | None, getattr(request.app.state, "media_storage", None))
    if (
        settings is not None
        and storage is not None
        and settings.app_env in {"staging", "production"}
    ):
        try:
            settings.validate_production_integrations()
            validate_storage_capabilities(settings=settings, storage=storage)
        except Exception as exc:
            logger.warning(
                "health.readiness.configuration_unready",
                extra={"error_type": type(exc).__name__},
            )
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"status": "unready", "database": "ok", "configuration": "unready"},
            )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content={"status": "ready", "database": "ok"},
    )


@router.get("/workers")
async def worker_health(request: Request) -> JSONResponse:
    """Sanitized worker heartbeat freshness and stall probe independent of API liveness."""
    session_factory = cast(
        async_sessionmaker[AsyncSession] | None,
        getattr(request.app.state, "session_factory", None),
    )
    settings = cast(Settings, request.app.state.settings)
    if session_factory is None:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "unready", "database": "unavailable"},
        )

    now = _utc_now()
    try:

        async def _load_workers() -> list[WorkerHealthEvaluation]:
            async with SqlAlchemyUnitOfWork(session_factory) as uow:
                repo = SqlAlchemyOutboxRepository(uow.session)
                worker_rows = await repo.list_worker_heartbeats()
                has_due = await repo.has_due_pending_outbox_jobs(now=now)
                return [
                    evaluate_worker_health(
                        row,
                        now=now,
                        stale_threshold_seconds=settings.worker_stale_threshold_seconds,
                        repeated_failure_threshold=settings.worker_repeated_failure_threshold,
                        has_due_pending_jobs=has_due,
                    )
                    for row in worker_rows
                ]

        evaluated = await asyncio.wait_for(_load_workers(), timeout=2.0)
    except Exception as exc:
        logger.warning(
            "health.workers.check_failed",
            extra={"error_type": type(exc).__name__},
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "unready", "database": "unavailable"},
        )
    active_workers = sum(1 for w in evaluated if w.status != WorkerLifecycleState.STOPPED.value)
    stale_workers = sum(1 for w in evaluated if w.is_stale)

    healthy = active_workers > 0 and stale_workers == 0
    overall = "ok" if healthy else ("degraded" if stale_workers > 0 else "unhealthy")

    return JSONResponse(
        status_code=status.HTTP_200_OK if healthy else status.HTTP_503_SERVICE_UNAVAILABLE,
        content={
            "status": overall,
            "stale_threshold_seconds": settings.worker_stale_threshold_seconds,
            "active_workers": active_workers,
            "stale_workers": stale_workers,
            "workers": [
                {
                    "worker_id": w.worker_id,
                    "worker_type": w.worker_type,
                    "state": w.status,
                    "heartbeat_age_seconds": w.heartbeat_age_seconds,
                    "consecutive_failures": w.consecutive_failures,
                    "is_stale": w.is_stale,
                    "stale_reasons": list(w.stale_reasons),
                }
                for w in evaluated
            ],
        },
    )


def _is_metrics_authorized(request: Request, settings: Settings) -> bool:
    configured = settings.metrics_auth_token.strip()
    if not configured:
        return settings.app_env not in {"staging", "production"}

    auth_header = request.headers.get("Authorization", "")
    presented = ""
    if auth_header.startswith("Bearer "):
        presented = auth_header[7:].strip()
    elif request.headers.get("X-Metrics-Token"):
        presented = request.headers["X-Metrics-Token"].strip()

    if not presented:
        return False
    return hmac.compare_digest(presented.encode("utf-8"), configured.encode("utf-8"))


@metrics_router.get("/metrics", include_in_schema=False)
async def prometheus_metrics(request: Request) -> PlainTextResponse:
    """Expose Prometheus text metrics combining HTTP counters and cross-process DB stats."""
    settings = cast(Settings, request.app.state.settings)
    if not settings.metrics_enabled:
        return PlainTextResponse("Not Found\n", status_code=status.HTTP_404_NOT_FOUND)
    if not _is_metrics_authorized(request, settings):
        return PlainTextResponse(
            "Unauthorized\n",
            status_code=status.HTTP_401_UNAUTHORIZED,
            headers={"WWW-Authenticate": "Bearer"},
        )

    registry = cast(MetricsRegistry, request.app.state.metrics)
    session_factory = cast(
        async_sessionmaker[AsyncSession] | None,
        getattr(request.app.state, "session_factory", None),
    )
    outbox_metrics = None
    worker_evaluations = None
    db_scrape_ok = False
    now = _utc_now()

    if session_factory is not None:
        try:

            async def _scrape_db() -> tuple[Any, list[WorkerHealthEvaluation]]:
                async with SqlAlchemyUnitOfWork(session_factory) as uow:
                    repo = SqlAlchemyOutboxRepository(uow.session)
                    om = await repo.get_health_metrics(now=now)
                    rows = await repo.list_worker_heartbeats()
                    has_due = await repo.has_due_pending_outbox_jobs(now=now)
                    evals = [
                        evaluate_worker_health(
                            row,
                            now=now,
                            stale_threshold_seconds=settings.worker_stale_threshold_seconds,
                            repeated_failure_threshold=settings.worker_repeated_failure_threshold,
                            has_due_pending_jobs=has_due,
                        )
                        for row in rows
                    ]
                    return om, evals

            outbox_metrics, worker_evaluations = await asyncio.wait_for(_scrape_db(), timeout=1.5)
            db_scrape_ok = True
        except Exception as exc:
            logger.warning(
                "metrics.db_scrape_failed",
                extra={"error_type": type(exc).__name__},
            )
            db_scrape_ok = False
    else:
        db_scrape_ok = True

    body = registry.render_prometheus(
        outbox_metrics=outbox_metrics,
        worker_evaluations=worker_evaluations,
        db_scrape_ok=db_scrape_ok,
    )
    return PlainTextResponse(
        content=body,
        status_code=status.HTTP_200_OK,
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )
