import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings, get_settings
from app.core.database import create_db_engine, create_session_factory
from app.core.logging import configure_logging
from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.auth.rate_limiter import PostgresSlidingWindowRateLimiter

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(UTC)


async def purge_stale_rate_limit_events(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    batch_size: int = 1000,
    max_batches: int = 50,
    clock: Callable[[], datetime] = _utc_now,
) -> int:
    """Purge expired rate-limit rows across bounded transactions for scheduled batch runs."""
    if max_batches < 1:
        raise ValueError("max_batches must be at least 1.")

    window_seconds = max(
        settings.password_reset_rate_limit_window_seconds,
        settings.login_rate_limit_window_seconds,
        settings.register_rate_limit_window_seconds,
        settings.password_reset_confirm_rate_limit_window_seconds,
        settings.openfoodfacts_rate_limit_window_seconds,
    )
    limiter = PostgresSlidingWindowRateLimiter(
        uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
        max_requests=1,
        window_seconds=window_seconds,
        clock=clock,
    )

    total_deleted = 0
    for _ in range(max_batches):
        deleted = await limiter.purge_expired_events(batch_size=batch_size)
        total_deleted += deleted
        if deleted < batch_size:
            break
    return total_deleted


async def _run_cli() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    engine = create_db_engine(settings)
    try:
        deleted = await purge_stale_rate_limit_events(
            session_factory=create_session_factory(engine),
            settings=settings,
        )
        logger.info("Purged stale rate-limit events", extra={"deleted_count": deleted})
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(_run_cli())
