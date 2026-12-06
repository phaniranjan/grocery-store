from collections import defaultdict, deque
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import uuid4

from sqlalchemy import delete, func, select, text

from app.core.exceptions import RateLimitExceededError
from app.core.uow import UnitOfWork
from app.modules.auth.models import RateLimitEventModel


def _utc_now() -> datetime:
    return datetime.now(UTC)


class RateLimiter(Protocol):
    """Atomic multi-key sliding-window rate-limiter contract."""

    async def check_and_consume(self, keys: Sequence[str]) -> None: ...


class InMemorySlidingWindowRateLimiter:
    """In-memory atomic multi-key sliding-window rate limiter for isolated unit/API tests."""

    def __init__(
        self,
        *,
        max_requests: int,
        window_seconds: int,
        clock: Callable[[], datetime] = _utc_now,
        error_message: str = "Too many password reset requests. Try again later.",
    ) -> None:
        self._max_requests = max_requests
        self._window = timedelta(seconds=window_seconds)
        self._clock = clock
        self._error_message = error_message
        self._buckets: dict[str, deque[datetime]] = defaultdict(deque)

    async def check_and_consume(self, keys: Sequence[str]) -> None:
        """Atomically verify all keys are within quota before recording timestamps."""
        ordered_keys = sorted(set(keys))
        if not ordered_keys:
            return

        now = self._clock()
        cutoff = now - self._window

        for key in ordered_keys:
            bucket = self._buckets[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self._max_requests:
                raise RateLimitExceededError(self._error_message)

        for key in ordered_keys:
            self._buckets[key].append(now)

    async def purge_expired_events(self, *, batch_size: int = 1000) -> int:
        """Remove up to batch_size expired rate-limit entries across inactive buckets."""
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1.")
        cutoff = self._clock() - self._window
        deleted = 0
        for key in list(self._buckets.keys()):
            bucket = self._buckets[key]
            while bucket and bucket[0] <= cutoff and deleted < batch_size:
                bucket.popleft()
                deleted += 1
            if not bucket:
                del self._buckets[key]
            if deleted >= batch_size:
                break
        return deleted


class PostgresSlidingWindowRateLimiter:
    """PostgreSQL-backed sliding-window rate limiter shared across workers/instances."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        max_requests: int,
        window_seconds: int,
        clock: Callable[[], datetime] = _utc_now,
        error_message: str = "Too many password reset requests. Try again later.",
    ) -> None:
        self._uow_factory = uow_factory
        self._max_requests = max_requests
        self._window = timedelta(seconds=window_seconds)
        self._clock = clock
        self._error_message = error_message

    async def check_and_consume(self, keys: Sequence[str]) -> None:
        """Check and consume quota for all keys inside one serialized PostgreSQL transaction."""
        ordered_keys = sorted(set(keys))
        if not ordered_keys:
            return

        now = self._clock()
        cutoff = now - self._window

        async with self._uow_factory() as uow:
            session = uow.session
            # Deterministic sorted advisory locks prevent deadlocks across concurrent
            # multi-key checks.
            for key in ordered_keys:
                await session.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended(:bucket_key, 0))"),
                    {"bucket_key": key},
                )

            await session.execute(
                delete(RateLimitEventModel).where(
                    RateLimitEventModel.bucket_key.in_(ordered_keys),
                    RateLimitEventModel.created_at <= cutoff,
                )
            )

            counts_result = await session.execute(
                select(RateLimitEventModel.bucket_key, func.count())
                .where(
                    RateLimitEventModel.bucket_key.in_(ordered_keys),
                    RateLimitEventModel.created_at > cutoff,
                )
                .group_by(RateLimitEventModel.bucket_key)
            )
            counts_by_key = {str(bucket_key): int(count) for bucket_key, count in counts_result}

            for key in ordered_keys:
                if counts_by_key.get(key, 0) >= self._max_requests:
                    await uow.rollback()
                    raise RateLimitExceededError(self._error_message)

            for key in ordered_keys:
                session.add(
                    RateLimitEventModel(
                        id=uuid4(),
                        bucket_key=key,
                        created_at=now,
                    )
                )
            await uow.commit()

    async def purge_expired_events(self, *, batch_size: int = 1000) -> int:
        """Delete at most batch_size oldest expired events globally in one transaction."""
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1.")

        cutoff = self._clock() - self._window
        stale_ids = (
            select(RateLimitEventModel.id)
            .where(RateLimitEventModel.created_at <= cutoff)
            .order_by(RateLimitEventModel.created_at.asc())
            .limit(batch_size)
        )
        delete_stmt = (
            delete(RateLimitEventModel)
            .where(RateLimitEventModel.id.in_(stale_ids))
            .returning(RateLimitEventModel.id)
        )

        async with self._uow_factory() as uow:
            deleted_ids = (await uow.session.scalars(delete_stmt)).all()
            await uow.commit()
            return len(deleted_ids)
