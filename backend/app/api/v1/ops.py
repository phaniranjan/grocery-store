"""Read-only Store Manager+ operational visibility endpoints for workers and outbox queues."""

from datetime import UTC, datetime
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.core.logging import redact_sensitive_text
from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.auth.dependencies import require_store_manager
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.notifications.repository import SqlAlchemyOutboxRepository
from app.modules.notifications.schemas import (
    AdminDeadLetterJobSummary,
    AdminOutboxObservabilityResponse,
    AdminWorkerHealthItemResponse,
    AdminWorkerHealthListResponse,
    WorkerLifecycleState,
)
from app.worker import evaluate_worker_health

admin_router = APIRouter(prefix="/api/v1/admin/ops", tags=["admin-ops"])


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _get_session_factory(request: Request) -> async_sessionmaker[AsyncSession]:
    return cast(async_sessionmaker[AsyncSession], request.app.state.session_factory)


@admin_router.get(
    "/workers",
    response_model=AdminWorkerHealthListResponse,
    status_code=status.HTTP_200_OK,
    summary="Inspect shared PostgreSQL worker heartbeats, progress, and stale detection",
)
async def get_admin_worker_health(
    request: Request,
    _: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
) -> AdminWorkerHealthListResponse:
    settings = cast(Settings, request.app.state.settings)
    now = _utc_now()
    async with SqlAlchemyUnitOfWork(_get_session_factory(request)) as uow:
        repo = SqlAlchemyOutboxRepository(uow.session)
        rows = await repo.list_worker_heartbeats()
        has_due_pending = await repo.has_due_pending_outbox_jobs(now=now)
        evaluated = [
            evaluate_worker_health(
                row,
                now=now,
                stale_threshold_seconds=settings.worker_stale_threshold_seconds,
                repeated_failure_threshold=settings.worker_repeated_failure_threshold,
                has_due_pending_jobs=has_due_pending,
            )
            for row in rows
        ]
    active_count = sum(1 for item in evaluated if item.status != WorkerLifecycleState.STOPPED.value)
    stale_count = sum(1 for item in evaluated if item.is_stale)
    overall_status: Literal["healthy", "degraded", "unhealthy"]
    if active_count == 0:
        overall_status = "unhealthy"
    elif stale_count > 0:
        overall_status = "degraded"
    else:
        overall_status = "healthy"

    return AdminWorkerHealthListResponse(
        status=overall_status,
        stale_threshold_seconds=settings.worker_stale_threshold_seconds,
        repeated_failure_threshold=settings.worker_repeated_failure_threshold,
        active_worker_count=active_count,
        stale_worker_count=stale_count,
        workers=[
            AdminWorkerHealthItemResponse(
                worker_id=item.worker_id,
                worker_type=item.worker_type,
                status=item.status,
                last_heartbeat_at=item.last_heartbeat_at,
                heartbeat_age_seconds=item.heartbeat_age_seconds,
                last_started_at=item.last_started_at,
                last_success_at=item.last_success_at,
                last_progress_at=item.last_progress_at,
                last_operation=item.last_operation,
                current_operation=item.current_operation,
                last_error=item.last_error,
                consecutive_failures=item.consecutive_failures,
                processed_count=item.processed_count,
                retry_count=item.retry_count,
                failed_count=item.failed_count,
                last_duration_ms=item.last_duration_ms,
                is_stale=item.is_stale,
                stale_reasons=list(item.stale_reasons),
            )
            for item in evaluated
        ],
    )


@admin_router.get(
    "/outbox",
    response_model=AdminOutboxObservabilityResponse,
    status_code=status.HTTP_200_OK,
    summary="Inspect outbox queue depth, oldest pending age, failures, and dead letters",
)
async def get_admin_outbox_observability(
    request: Request,
    _: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
) -> AdminOutboxObservabilityResponse:
    now = _utc_now()
    async with SqlAlchemyUnitOfWork(_get_session_factory(request)) as uow:
        repo = SqlAlchemyOutboxRepository(uow.session)
        metrics = await repo.get_health_metrics(now=now)
        workers = await repo.list_worker_heartbeats()
        dlq_jobs = await repo.list_recent_dead_letter_jobs(limit=20)
        total_retries = sum(w.retry_count for w in workers)
        total_failures = sum(w.failed_count for w in workers)
        max_consecutive = max((w.consecutive_failures for w in workers), default=0)
        dlq_summaries = [
            AdminDeadLetterJobSummary(
                id=job.id,
                job_type=job.job_type,
                attempts=job.attempts,
                max_attempts=job.max_attempts,
                dead_lettered_at=job.dead_lettered_at,
                last_error=redact_sensitive_text(job.last_error)[:500] if job.last_error else None,
                created_at=job.created_at,
            )
            for job in dlq_jobs
        ]

    return AdminOutboxObservabilityResponse(
        pending=metrics.pending,
        processing=metrics.processing,
        sent=metrics.sent,
        dead_letter=metrics.dead_letter,
        stuck_processing=metrics.stuck_processing,
        oldest_pending_created_at=metrics.oldest_pending_created_at,
        oldest_pending_age_seconds=metrics.oldest_pending_age_seconds,
        last_success_at=metrics.last_success_at,
        total_worker_retries=total_retries,
        total_worker_failures=total_failures,
        max_worker_consecutive_failures=max_consecutive,
        recent_dead_letter_jobs=dlq_summaries,
    )
