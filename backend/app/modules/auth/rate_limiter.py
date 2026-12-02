from collections import defaultdict, deque
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from app.core.exceptions import RateLimitExceededError


def _utc_now() -> datetime:
    return datetime.now(UTC)


class SlidingWindowRateLimiter:
    """In-memory sliding-window rate limiter keyed by IP and/or normalized email."""

    def __init__(
        self,
        *,
        max_requests: int,
        window_seconds: int,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._max_requests = max_requests
        self._window = timedelta(seconds=window_seconds)
        self._clock = clock
        self._buckets: dict[str, deque[datetime]] = defaultdict(deque)

    def check(self, key: str) -> None:
        """Record a request timestamp for key or raise RateLimitExceededError if capped."""
        now = self._clock()
        cutoff = now - self._window
        bucket = self._buckets[key]

        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

        if len(bucket) >= self._max_requests:
            raise RateLimitExceededError("Too many password reset requests. Try again later.")

        bucket.append(now)
