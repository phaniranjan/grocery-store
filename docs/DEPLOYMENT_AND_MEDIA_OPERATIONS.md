# Production Configuration & Media Storage Operations Guide

This document describes environment validation, persistent S3-compatible product media storage, and background lifecycle recovery introduced in **Increment 3G.12.1** (and operationalized alongside reliability/observability in **3G.12.2** and production deployment readiness in **3G.12.3**).

> [!IMPORTANT]
> For end-to-end database backup/restore verification, staging migration sequencing (`docker-compose.staging.yml`), live S3/Stripe/SES smoke checks (`scripts.verify_deployment`), rollback steps, and binary Pass/Fail cutover criteria, see [PRODUCTION_READINESS_RUNBOOK.md](./PRODUCTION_READINESS_RUNBOOK.md).

---

## 1. Media Storage Backends (`MediaStorageProvider`)

All product media operations route through `MediaStorageProvider` instantiated centrally by `build_media_storage_provider(settings)` in `backend/app/modules/catalogue/storage_factory.py`.

| Backend (`MEDIA_STORAGE_BACKEND`) | Supported Environments | Persistence | Lifecycle Cleanup | Intended Use |
| :--- | :--- | :--- | :--- | :--- |
| **`local`** (`LocalMediaStorageProvider`) | `local`, `test` **only** | Ephemeral local/Compose volume | Filesystem scan (`scan_objects_older_than`) | Local developer machine & CI E2E |
| **`s3`** (`S3MediaStorageProvider`) | `local` (MinIO), `staging`, `production` | Persistent object storage | S3 `ListObjectsV2` cursor pagination + `HEAD` (`object_exists`) | Staging & production object stores (AWS S3, Cloudflare R2, MinIO, DigitalOcean Spaces) |

### Security & Bucket Privacy Guarantees
- **Canonical Keys & Prefix Isolation**: Database rows in `catalogue_media_assets` store canonical validated keys (`products/{product_id}/{32-hex}.{jpg|png|webp}`). `MEDIA_S3_KEY_PREFIX` scopes physical S3 keys (e.g., `prod/catalogue/products/...`), ensuring `ListObjectsV2` and deletions never cross into sibling environment prefixes.
- **Private Bucket by Default**: When `MEDIA_S3_PUBLIC_BASE_URL` is unset, `public_url` resolves to `/api/media/{storage_key}`, streaming through `CatalogueService.get_public_media` (`GET /api/v1/media/{storage_key}`) **only after verifying a committed `catalogue_media_assets` row in PostgreSQL**. Unapproved enrichment candidates and transient uploads are never exposed directly from the bucket.
- **No Secret Leakage**: `S3MediaStorageProvider.__repr__` and error logging explicitly exclude AWS access keys, secret keys, and `Authorization` headers.
- **External Enrichment Gating**: `CATALOGUE_ENRICHMENT_ALLOW_EXTERNAL_IMAGES=false` by default and fails closed if enabled without a persistent + cleanup-capable storage backend (`validate_storage_capabilities`). Existing HTTPS, allowlisted host, IP-pinned DNS/SSRF (`_PinnedPublicIpTransport`), redirect blocking, magic-byte sniffing, and open-license/attribution requirements remain enforced.

---

## 2. Production Configuration Safeguards

Startup validation executes in both FastAPI (`create_app` lifespan) and the background worker (`run_worker_main`) via `Settings` model validators and `Settings.validate_production_integrations()`:

1. **Persistent Media Mandatory in Staging/Production**: Starting API or worker with `APP_ENV=staging` or `APP_ENV=production` while `MEDIA_STORAGE_BACKEND=local` fails fast at startup.
2. **S3 Settings Validation**: When `MEDIA_STORAGE_BACKEND=s3`, `MEDIA_S3_BUCKET`, `MEDIA_S3_REGION`, `MEDIA_S3_ACCESS_KEY_ID`, and `MEDIA_S3_SECRET_ACCESS_KEY` are validated immediately, along with `MEDIA_S3_KEY_PREFIX` traversal checks, mandatory HTTPS on configured `MEDIA_S3_ENDPOINT_URL` in both `staging` and `production` (`http://` allowed in `local`/`test` for MinIO), and non-loopback / `MEDIA_S3_PUBLIC_BASE_URL` HTTPS checks in `production`.
3. **Database TLS & Connection Budget**: `DB_SSL_REQUIRED=true` is mandatory when `APP_ENV=production` unless `ALLOW_UNENCRYPTED_DB_IN_PRODUCTION=true` is explicitly set. `DB_POOL_SIZE + DB_MAX_OVERFLOW` multiplied by `DB_EXPECTED_PROCESS_COUNT` cannot exceed `DB_POSTGRES_MAX_CONNECTIONS`.
4. **Network, CORS, Host & Proxy Controls**:
   - `TRUSTED_PROXY_IPS`: Every comma-separated CIDR/IP is validated at startup via `ipaddress.ip_network`.
   - `TRUSTED_HOSTS`: Registers Starlette `TrustedHostMiddleware`; all `*` wildcard patterns (exact `*` as well as subdomain patterns such as `*.example.com` or `api.*.example.com`) are rejected in `staging` and `production`.
   - `CORS_ALLOWED_ORIGINS`: Registers Starlette `CORSMiddleware` when non-empty; `*` wildcards and non-HTTPS origins are rejected in `staging` and `production`.
5. **External Service Endpoints & Secrets**: Non-dev `DATABASE_URL`, `>=32`-char `JWT_SECRET_KEY`, `>=32`-char `OUTBOX_ENCRYPTION_KEY`, `APP_DEBUG=false`, Stripe live keys (`ENABLE_LOCAL_PAYMENT_SIMULATION=false`), SES configuration, and public HTTPS endpoints (`STRIPE_API_BASE_URL`, `OPENFOODFACTS_BASE_URL`) are enforced in `production`.
6. **Next.js BFF Safeguards (`web/src/lib/env.ts`)**: `NEXT_PUBLIC_API_BASE_URL` and `APP_ORIGIN` require `https://` in `production` while allowing explicit internal VPC HTTP overrides via server-only `API_BASE_URL`.

See [env.production.example](./env.production.example) for a placeholder-only production environment template (do not commit real secrets).

---

## 3. Media Lifecycle & Orphan Recovery

All media cleanup runs inside the existing `OutboxWorker` maintenance schedule (`run_catalogue_enrichment_maintenance_with_report` in `backend/app/modules/catalogue/enrichment/maintenance.py`), never in a separate job framework.

### Concurrency & Transaction Isolation
1. **Multi-Instance Lock**: Acquires a PostgreSQL session advisory lock (`pg_try_advisory_lock` using `MEDIA_CLEANUP_ADVISORY_LOCK_ID`) on an `AUTOCOMMIT` connection so multiple worker replicas never execute overlapping destructive cleanups.
2. **No DB Locks Across S3 Network I/O**: All S3 HTTP requests (`ListObjectsV2`, `HEAD`, `DELETE`) execute outside open PostgreSQL transactions using short read/write `SqlAlchemyUnitOfWork` scopes only for database lookups and checkpoint commits.
3. **Resumable Bounded Checkpoints (`catalogue_media_scan_checkpoints`)**: Both orphan detection (`scan_name='orphan_media'`, `start-after` object key cursor, bounded by `MEDIA_ORPHAN_SCAN_BATCH_SIZE=200`) and missing-object detection (`scan_name='missing_media'`, `(created_at, id)` keyset cursor backed by `ix_catalogue_media_assets_created_id`, bounded by `MEDIA_MISSING_SCAN_BATCH_SIZE=200`) persist progress across worker runs and restarts, wrapping to `NULL` only at end-of-scan and freezing on partial delete failures or dependency outages so large buckets cannot starve later orphans/assets.

### Recovery Scenarios Handled
| Scenario | Mechanism | Safety Guarantee |
| :--- | :--- | :--- |
| **Uploaded object left behind after failed/rolled-back DB Tx** | Immediate compensation `delete_object` logs warning on failure; worker `purge_orphaned_media_objects_with_report` scans objects in bounded cursor batches and deletes objects absent from `catalogue_media_assets`. | Enforces `CATALOGUE_MEDIA_ORPHAN_GRACE_HOURS` (default `24h`) so active in-flight uploads are never deleted. |
| **Retired old image whose post-commit `delete_object` failed** | Committed replacement removes old `catalogue_media_assets` row; next worker orphan passes advance across persistent checkpoints and delete stale S3 keys after grace window. | Re-checking `filter_existing_media_storage_keys` avoids deleting active assets; checkpoints never advance across partial delete errors. |
| **Committed DB asset whose S3 object is missing** | `detect_missing_media_objects` samples committed records older than `MEDIA_MISSING_OBJECT_GRACE_HOURS` (default `1h`) via resumable `(created_at, id)` keyset pagination and `storage.object_exists`. | Logs `catalogue.media.missing_object_detected` with `media_asset_id`/`storage_key` without auto-deleting product rows on transient anomalies. |
| **Database or storage outage during maintenance** | Exceptions during `scan_objects_older_than`, `object_exists`, or DB lookups abort the pass cleanly (`aborted_due_to_dependency_error=True`) without advancing checkpoints. | Zero objects deleted, zero false missing-object alerts, and zero skipped cursors when dependencies are degraded. |
| **Partial delete failures or worker crash mid-pass** | Per-object failures log `catalogue.media.orphan_delete_failed`, freeze `cursor_after_key` before the first failed key, and increment `orphan_delete_failures`; PostgreSQL auto-releases session advisory lock on disconnect. | Subsequent scheduled passes remain idempotent and resume cleanly across worker restarts. |

---

## 4. Validating Persistent Storage Locally & Before Cutover

### Local S3 Validation via Docker Compose (MinIO)
1. Start the optional S3-compatible MinIO container alongside Postgres/Backend/Worker:
   ```powershell
   docker compose --profile fullstack --profile s3 up -d --build
   ```
2. Create bucket `grocery-local-media` in MinIO Console (`http://127.0.0.1:9001`, credentials in `docker-compose.yml` or `.env`), then point backend/worker env vars at it:
   ```dotenv
   MEDIA_STORAGE_BACKEND=s3
   MEDIA_S3_BUCKET=grocery-local-media
   MEDIA_S3_REGION=eu-west-1
   MEDIA_S3_ENDPOINT_URL=http://minio:9000
   MEDIA_S3_ACCESS_KEY_ID=grocery_minio_user
   MEDIA_S3_SECRET_ACCESS_KEY=grocery_minio_dev_password
   MEDIA_S3_KEY_PREFIX=local-test
   MEDIA_S3_FORCE_PATH_STYLE=true
   ```
3. Upload a product image via `/admin/catalogue`, verify `/api/media/{key}` streams it back cleanly, then delete the image and verify `python -m app.worker --once` logs `catalogue.media.maintenance_outcome` without errors.

### Staging / Production Pre-Cutover Checklist (Still Required Operational Verification)
- Confirm bucket exists in target AWS region (`eu-west-1`), has public access blocked, default encryption enabled, and IAM policy grants only scoped `s3:PutObject`, `s3:GetObject`, `s3:DeleteObject`, `s3:ListBucket` on the configured prefix.
- Verify `GET /health/ready`, admin image upload + `/api/media/{key}` retrieval, delete compensation, and worker `--once` maintenance execution against the real staging bucket before enabling production traffic.

---

## 5. Reliability, Correlation & Observability (`3G.12.2`)

### Correlation IDs & Scrubbed Structured Logs
- **Cross-Stack Tracing**: Both Next.js BFF (`web/src/lib/observability.ts`) and FastAPI (`backend/app/main.py`, `backend/app/api/error_handlers.py`) accept a valid incoming `X-Correlation-ID` / `X-Request-ID` (`^[A-Za-z0-9._:-]{1,128}$`) or generate a UUIDv4, returning both headers on every response and propagating `correlation_id` through outbox payloads into `OutboxWorker` / `OutboxProcessorService`.
- **Log Schema & Secret Redaction**: Logs include `timestamp`, `severity`, `service`, `component`, `environment`, `correlation_id`, `request_id`, plus `operation`, `duration_ms`, `outcome`, `error_code`, and `error_type`. DSN passwords, Bearer/Basic tokens, cookies, secrets, and emails are recursively scrubbed across strings, dictionaries, arrays/lists, and tuples.

### Worker Heartbeats, Stuck Detection & Shutdown Drain
- **Independent Periodic PostgreSQL Liveness**: `OutboxWorker` persists heartbeats in `worker_heartbeats` (`0015_worker_heartbeats`) via an independent periodic background task (`WORKER_HEARTBEAT_INTERVAL_SECONDS`, default `15.0s`) alongside immediate lifecycle/progress/error writes. All DB heartbeat writes are serialized under an `asyncio.Lock` with a bounded `3.0s` timeout so concurrent writes never overlap and terminal `STOPPED`/`ERROR` snapshots cannot be overwritten by stale state. Periodic liveness ticks update `last_heartbeat_at` only and never advance `last_progress_at`.
- **Duplicate-Loop Guard & Strict Shutdown Deadline**: Only one `run_forever()` loop may run per process. On `SIGINT`/`SIGTERM`, the worker immediately transitions to `DRAINING`, stops claiming new work, and allows in-flight work to finish only within the remaining `WORKER_SHUTDOWN_GRACE_SECONDS` (default `25.0s`). If shutdown drains cleanly before the deadline, it persists `STOPPED`; if the deadline expires, it cancels in-flight work safely, disposes dispatcher HTTP clients and DB engine, records `ERROR` (`shutdown_timed_out=True`, exit status `1` from `run_worker_main`), and leaves interrupted `PROCESSING` outbox rows to recover automatically via lease expiry (`OUTBOX_LEASE_TTL_SECONDS`).
- **Timeout & Lease Sizing Relationship**:
  - `OUTBOX_EXECUTION_TIMEOUT_SECONDS` (default `30.0s`) bounds each individual outbox job dispatch attempt during normal processing.
  - `WORKER_SHUTDOWN_GRACE_SECONDS` (default `25.0s`) is a hard ceiling from signal receipt to process exit; configure it below the container orchestrator `stop_grace_period` / Kubernetes `terminationGracePeriodSeconds` (e.g., `25s` worker grace under `35s` container grace). If a slow batch exceeds remaining grace, the worker cancels rather than waiting for `OUTBOX_EXECUTION_TIMEOUT_SECONDS`.
  - `OUTBOX_LEASE_TTL_SECONDS` (default `120s`) must exceed `OUTBOX_EXECUTION_TIMEOUT_SECONDS` and `WORKER_SHUTDOWN_GRACE_SECONDS` so active jobs do not lose their lease while executing, while jobs cancelled on a hard shutdown deadline become reclaimable once the lease expires (`reap_stuck_leases`). Because external SES/FCM delivery and the follow-up DB completion write cannot share one distributed transaction, reaped interrupted jobs follow at-least-once delivery semantics.
- **Stuck-Worker Detection**: `/health/workers` and `/api/v1/admin/ops/workers` evaluate `HEARTBEAT_EXPIRED` (`> WORKER_STALE_THRESHOLD_SECONDS`), `PROGRESS_STALLED` (due pending jobs exist while `last_progress_at` exceeds threshold — even when `last_heartbeat_at` stays fresh), and `REPEATED_FAILURES` (`>= WORKER_REPEATED_FAILURE_THRESHOLD`) **without** auto-killing worker processes from inside application code.

### Prometheus Metrics & Token Protection (`/metrics`)
- **Zero-Dependency Exposition (`backend/app/core/metrics.py`)**: Exposes HTTP request counters (`http_requests_total`), latency histograms (`http_request_duration_seconds_*`), and bounded error category counters (`http_errors_total`) using matched FastAPI route templates only (`"unmatched"` fallback) to prevent high-cardinality label explosion.
- **Multi-Process Worker Visibility**: At scrape time, `GET /metrics` runs a short-timeout (`<= 1.5s`) read query against PostgreSQL (`worker_heartbeats` + `outbox_jobs`) so worker heartbeat age, staleness, processed items, retries, failures, consecutive failures, queue depth, and `outbox_oldest_pending_age_seconds` are accurate across separate worker containers/processes.
- **Staging & Production Token Requirement**: `METRICS_AUTH_TOKEN` (`>= 32` characters) is validated at startup in `staging` and `production` when `METRICS_ENABLED=true`, checked via constant-time `hmac.compare_digest` (`Authorization: Bearer <token>` or `X-Metrics-Token`), and never logged.

---

## 6. Deployment Verification & Backup Controls (`3G.12.3`)

- **Backup Snapshot Consistency & Permissions (`backend/scripts/db_backup_restore.py`)**: Backups default to an exported PostgreSQL repeatable-read snapshot (`pg_export_snapshot()` shared across `pg_dump --snapshot` and manifest counts, marked `snapshot_consistency="exported_repeatable_read"`, `authoritative_row_counts=true`), or explicitly mark separate-connection counts as observational (`"observational_post_dump"`, `authoritative_row_counts=false`) so live writes never trigger false restore failures. Backups create missing directories with `0700`, pre-restrict staging dump/manifest files to `0600` before writing, and remove temporary files cleanly on interruption/failure (POSIX enforcement; use encrypted volumes/ACL protection on Windows and remote backup stores).
- **Mandatory Deployment Gate Semantics (`backend/scripts/verify_deployment.py`)**: In `APP_ENV=production`, `config`, `s3_storage`, `stripe`, `ses` (`SES_ENABLED=true`, `SendingEnabled=true`, `ProductionAccessEnabled=true`), and `smoke_endpoints` are mandatory; any `FAIL` or skipped mandatory check forces non-zero CLI exit status (`1`), while `APP_ENV=staging` permits optional disabled SES (`SKIP`) or sandboxed SES (`PASS` with `ses_mode="sandbox"`). See [PRODUCTION_READINESS_RUNBOOK.md](./PRODUCTION_READINESS_RUNBOOK.md) for exact commands, rollback procedures, and Pass/Fail cutover criteria.
