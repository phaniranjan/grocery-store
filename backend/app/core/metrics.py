"""Lightweight, vendor-neutral Prometheus text-exposition metrics recorder."""

from __future__ import annotations

import threading
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.modules.notifications.schemas import OutboxHealthMetrics
    from app.worker import WorkerHealthEvaluation

HTTP_DURATION_BUCKETS: tuple[float, ...] = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
)

BOUNDED_ERROR_CATEGORIES: frozenset[str] = frozenset(
    {
        "validation",
        "authentication",
        "permission",
        "not_found",
        "conflict",
        "rate_limit",
        "external_unavailable",
        "domain_error",
        "internal_server_error",
        "client_error",
    }
)


def escape_prometheus_label_value(value: str) -> str:
    """Escape backslashes, quotes, and newlines per Prometheus text format 0.0.4."""
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _format_labels(labels: dict[str, str]) -> str:
    if not labels:
        return ""
    pairs = ",".join(
        f'{key}="{escape_prometheus_label_value(value)}"' for key, value in sorted(labels.items())
    )
    return f"{{{pairs}}}"


class MetricsRegistry:
    """Thread-safe in-process HTTP metrics registry combined with cross-process DB scrape data."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._http_requests: dict[tuple[str, str, str, str], int] = defaultdict(int)
        self._http_duration_buckets: dict[tuple[str, str], list[int]] = {}
        self._http_duration_sum: dict[tuple[str, str], float] = defaultdict(float)
        self._http_duration_count: dict[tuple[str, str], int] = defaultdict(int)
        self._http_errors: dict[str, int] = defaultdict(int)

    def record_http_request(
        self,
        *,
        method: str,
        route: str,
        status_code: int,
        duration_seconds: float,
        error_category: str | None = None,
    ) -> None:
        clean_method = method.upper()[:16]
        clean_route = route[:128]
        status_str = str(status_code)
        status_class = f"{status_code // 100}xx"
        safe_duration = max(0.0, float(duration_seconds))

        with self._lock:
            self._http_requests[(clean_method, clean_route, status_str, status_class)] += 1
            hist_key = (clean_method, clean_route)
            counts = self._http_duration_buckets.get(hist_key)
            if counts is None:
                counts = [0] * (len(HTTP_DURATION_BUCKETS) + 1)
                self._http_duration_buckets[hist_key] = counts
            for idx, bound in enumerate(HTTP_DURATION_BUCKETS):
                if safe_duration <= bound:
                    counts[idx] += 1
            counts[-1] += 1
            self._http_duration_sum[hist_key] += safe_duration
            self._http_duration_count[hist_key] += 1

            if status_code >= 400:
                resolved_category = (
                    error_category
                    if error_category in BOUNDED_ERROR_CATEGORIES
                    else ("internal_server_error" if status_code >= 500 else "client_error")
                )
                self._http_errors[resolved_category] += 1

    def render_prometheus(
        self,
        *,
        outbox_metrics: OutboxHealthMetrics | None = None,
        worker_evaluations: Sequence[WorkerHealthEvaluation] | None = None,
        db_scrape_ok: bool = True,
    ) -> str:
        """Render in-process HTTP metrics and PostgreSQL-backed cross-process worker metrics."""
        lines: list[str] = []

        with self._lock:
            http_reqs = dict(self._http_requests)
            hist_buckets = {k: list(v) for k, v in self._http_duration_buckets.items()}
            hist_sums = dict(self._http_duration_sum)
            hist_counts = dict(self._http_duration_count)
            http_errs = dict(self._http_errors)

        lines.extend(
            [
                "# HELP http_requests_total Total HTTP requests processed by method, route, "
                "and status.",
                "# TYPE http_requests_total counter",
            ]
        )
        for (method, route, status_code, status_class), count in sorted(http_reqs.items()):
            lbl = _format_labels(
                {
                    "method": method,
                    "route": route,
                    "status_class": status_class,
                    "status_code": status_code,
                }
            )
            lines.append(f"http_requests_total{lbl} {count}")

        lines.extend(
            [
                "# HELP http_request_duration_seconds HTTP request duration in seconds.",
                "# TYPE http_request_duration_seconds histogram",
            ]
        )
        for (method, route), counts in sorted(hist_buckets.items()):
            for idx, bound in enumerate(HTTP_DURATION_BUCKETS):
                lbl = _format_labels({"method": method, "route": route, "le": str(bound)})
                lines.append(f"http_request_duration_seconds_bucket{lbl} {counts[idx]}")
            inf_lbl = _format_labels({"method": method, "route": route, "le": "+Inf"})
            lines.append(f"http_request_duration_seconds_bucket{inf_lbl} {counts[-1]}")
            base_lbl = _format_labels({"method": method, "route": route})
            lines.append(
                f"http_request_duration_seconds_sum{base_lbl} {hist_sums[(method, route)]:.6f}"
            )
            lines.append(
                f"http_request_duration_seconds_count{base_lbl} {hist_counts[(method, route)]}"
            )

        lines.extend(
            [
                "# HELP http_errors_total Total HTTP error responses by bounded error category.",
                "# TYPE http_errors_total counter",
            ]
        )
        for category, count in sorted(http_errs.items()):
            lbl = _format_labels({"error_category": category})
            lines.append(f"http_errors_total{lbl} {count}")

        lines.extend(
            [
                "# HELP metrics_db_scrape_success Whether PostgreSQL worker/outbox metrics "
                "succeeded (1 or 0).",
                "# TYPE metrics_db_scrape_success gauge",
                f"metrics_db_scrape_success {1 if db_scrape_ok else 0}",
            ]
        )

        if outbox_metrics is not None:
            stuck_count = outbox_metrics.stuck_processing
            oldest_age = outbox_metrics.oldest_pending_age_seconds or 0.0
            lines.extend(
                [
                    "# HELP outbox_jobs_total Current count of outbox jobs grouped by status.",
                    "# TYPE outbox_jobs_total gauge",
                    f'outbox_jobs_total{{status="pending"}} {outbox_metrics.pending}',
                    f'outbox_jobs_total{{status="processing"}} {outbox_metrics.processing}',
                    f'outbox_jobs_total{{status="sent"}} {outbox_metrics.sent}',
                    f'outbox_jobs_total{{status="dead_letter"}} {outbox_metrics.dead_letter}',
                    f'outbox_jobs_total{{status="stuck_processing"}} {stuck_count}',
                    "# HELP outbox_oldest_pending_age_seconds Age of oldest PENDING outbox job.",
                    "# TYPE outbox_oldest_pending_age_seconds gauge",
                    f"outbox_oldest_pending_age_seconds {oldest_age}",
                ]
            )
            if isinstance(outbox_metrics.last_success_at, datetime):
                last_ts = f"{outbox_metrics.last_success_at.timestamp():.3f}"
                lines.extend(
                    [
                        "# HELP outbox_last_success_timestamp_seconds Latest worker outbox "
                        "success timestamp.",
                        "# TYPE outbox_last_success_timestamp_seconds gauge",
                        f"outbox_last_success_timestamp_seconds {last_ts}",
                    ]
                )

        if worker_evaluations is not None:
            active_workers = sum(1 for w in worker_evaluations if w.status != "STOPPED")
            stale_workers = sum(1 for w in worker_evaluations if w.is_stale)
            lines.extend(
                [
                    "# HELP worker_active_total Non-stopped background worker instances in DB.",
                    "# TYPE worker_active_total gauge",
                    f"worker_active_total {active_workers}",
                    "# HELP worker_stale_total Workers currently flagged stale or failing.",
                    "# TYPE worker_stale_total gauge",
                    f"worker_stale_total {stale_workers}",
                    "# HELP worker_heartbeat_age_seconds Seconds since last worker heartbeat.",
                    "# TYPE worker_heartbeat_age_seconds gauge",
                ]
            )
            for item in worker_evaluations:
                lbl = _format_labels(
                    {
                        "worker_id": item.worker_id,
                        "worker_type": item.worker_type,
                        "status": item.status,
                    }
                )
                lines.append(f"worker_heartbeat_age_seconds{lbl} {item.heartbeat_age_seconds}")

            lines.extend(
                [
                    "# HELP worker_stale Whether worker is considered stale (1) or healthy (0).",
                    "# TYPE worker_stale gauge",
                ]
            )
            for item in worker_evaluations:
                lbl = _format_labels({"worker_id": item.worker_id, "worker_type": item.worker_type})
                lines.append(f"worker_stale{lbl} {1 if item.is_stale else 0}")

            lines.extend(
                [
                    "# HELP worker_items_processed_total Cumulative processed items per worker.",
                    "# TYPE worker_items_processed_total counter",
                ]
            )
            for item in worker_evaluations:
                lbl = _format_labels({"worker_id": item.worker_id, "worker_type": item.worker_type})
                lines.append(f"worker_items_processed_total{lbl} {item.processed_count}")

            lines.extend(
                [
                    "# HELP worker_retries_total Cumulative item retries triggered per worker.",
                    "# TYPE worker_retries_total counter",
                ]
            )
            for item in worker_evaluations:
                lbl = _format_labels({"worker_id": item.worker_id, "worker_type": item.worker_type})
                lines.append(f"worker_retries_total{lbl} {item.retry_count}")

            lines.extend(
                [
                    "# HELP worker_failures_total Cumulative failures recorded per worker.",
                    "# TYPE worker_failures_total counter",
                ]
            )
            for item in worker_evaluations:
                lbl = _format_labels({"worker_id": item.worker_id, "worker_type": item.worker_type})
                lines.append(f"worker_failures_total{lbl} {item.failed_count}")

            lines.extend(
                [
                    "# HELP worker_consecutive_failures Consecutive failures per worker.",
                    "# TYPE worker_consecutive_failures gauge",
                ]
            )
            for item in worker_evaluations:
                lbl = _format_labels({"worker_id": item.worker_id, "worker_type": item.worker_type})
                lines.append(f"worker_consecutive_failures{lbl} {item.consecutive_failures}")

            lines.extend(
                [
                    "# HELP worker_last_duration_seconds Last worker tick duration in seconds.",
                    "# TYPE worker_last_duration_seconds gauge",
                ]
            )
            for item in worker_evaluations:
                if item.last_duration_ms is not None:
                    lbl = _format_labels(
                        {"worker_id": item.worker_id, "worker_type": item.worker_type}
                    )
                    lines.append(
                        f"worker_last_duration_seconds{lbl} {item.last_duration_ms / 1000.0:.6f}"
                    )

        return "\n".join(lines) + "\n"
