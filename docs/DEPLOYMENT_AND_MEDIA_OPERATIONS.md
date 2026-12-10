# Production Configuration & Media Storage Operations Guide

This document describes environment validation, persistent S3-compatible product media storage, and background lifecycle recovery introduced in **Increment 3G.12.1**.

> [!IMPORTANT]
> Implementing `S3MediaStorageProvider` and startup safeguards establishes the application-level building blocks for persistent media storage, but **does not by itself certify production readiness**. Before production cutover, operators must still provision real staging/production object storage credentials, configure bucket lifecycle/encryption policies, run end-to-end validation against a live S3-compatible bucket, and verify alert monitoring on worker maintenance logs.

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
