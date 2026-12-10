# Production Deployment Readiness Runbook & Go-Live Checklist (`3G.12.3`)

This runbook completes the infrastructure-readiness series (`3G.12.1` → `3G.12.2` → `3G.12.3`) for the Grocery Store modular monolith (FastAPI API, Outbox Worker, Next.js BFF/UI, PostgreSQL 16, and S3-compatible media storage) without introducing Kubernetes or external orchestrator complexity.

---

## 1. Database Backup, Recovery & Restore Validation

### Backup & Verification Tooling (`backend/scripts/db_backup_restore.py`)
All PostgreSQL backups pass credentials solely via `PGPASSWORD`/`PGSSLMODE` environment variables (never on CLI arguments or logs) and write an adjacent `.manifest.json` containing the SHA-256 checksum, byte size, UTC timestamp, `alembic_version`, and core table row counts.

- **Create Verified Backup** (always use PostgreSQL 16 `pg_dump`/`pg_restore` client binaries matching the PostgreSQL 16 server major version so v17+ GUCs such as `transaction_timeout` are not emitted):
  ```powershell
  python -m scripts.db_backup_restore backup --output /backups/grocery_pre_deploy.dump
  ```
- **Snapshot Consistency Guarantee (`snapshot_consistency`)**:
  - **Default (`exported_repeatable_read`, `authoritative_row_counts=true`)**: Opens a `REPEATABLE READ READ ONLY` transaction, exports a single MVCC snapshot via `pg_export_snapshot()`, reads `alembic_version` + table counts inside that transaction, and runs single-process `pg_dump --snapshot=<id>` while that transaction remains open. Concurrent live writes during backup are excluded identically from both the `.dump` archive and manifest counts. Operational prerequisite: direct PostgreSQL connection with the same role as `pg_dump` (PgBouncer transaction pooling cannot hold exported snapshots across connections).
  - **Fallback (`--no-exported-snapshot` → `observational_post_dump`, `authoritative_row_counts=false`)**: Collects row counts separately from `pg_dump`. Manifest row counts are preserved purely as informational metadata (`snapshot_consistency: "observational_post_dump"`); restore validation **does not** enforce row-count equality on observational manifests so concurrent production writes never cause false restore failures, while SHA-256, byte size, `alembic_version`, schema presence, and financial invariants (`0` orphan payments, `0` negative loyalty balances) remain strictly enforced.
- **Backup Filesystem Permissions & Storage Protection**:
  - Sensitive customer and financial backups are staged via temporary files pre-created with POSIX mode `0600` (`owner read/write only`) before `pg_dump` or manifest JSON writes, then atomically promoted via `os.replace` so partial/interrupted runs leave zero partial dumps or half-written manifests behind.
  - Newly created backup parent directories use POSIX mode `0700` (`owner access only`); permissions on pre-existing parent directories are never weakened or overwritten.
  - On Windows (`os.name == "nt"`), POSIX mode bits do not enforce multi-user isolation—operators must rely on NTFS ACLs/encrypted volumes locally and store production backups only on encrypted volumes or KMS-encrypted private S3 buckets with short retention and strict IAM read policies.
- **Restore With Mandatory Integrity & Target Guard**:
  ```powershell
  python -m scripts.db_backup_restore restore `
    --dump /backups/grocery_pre_deploy.dump `
    --confirm-target-db grocery_prod `
    --target-url "$env:TARGET_DATABASE_URL"
  ```
  - Refuses restore if SHA-256 or byte size mismatches `.manifest.json`.
  - Refuses restore unless `--confirm-target-db` matches the target database name in the URL.
  - Restores atomically (`pg_restore --single-transaction --clean --if-exists --no-owner --no-acl`) and immediately runs `verify_restored_database_invariants`.

### PostgreSQL Recovery & PITR Standards
- **Automated Daily Snapshot + Continuous WAL Archiving (RDS/Managed PostgreSQL)**:
  - **RPO Target**: <= 5 minutes (continuous WAL archiving enabled).
  - **RTO Target**: <= 30 minutes (verified via scratch-DB restore drill).
  - **Mandatory Drill Frequency**: Before initial production cutover and monthly thereafter.
- **Post-Restore Integrity Checks (`verify-integrity`)**:
  - `alembic_version` equals repository head (`0015_worker_heartbeats` or current head).
  - Core tables (`users`, `products`, `orders`, `payments`, `refunds`, `loyalty_transactions`, `outbox_jobs`, `catalogue_media_assets`, `worker_heartbeats`) match expected row counts.
  - Relational/financial invariants: `0` orphan payments without matching order; `0` negative `loyalty_accounts.points_balance` rows.

---

## 2. Staging Deployment Configuration & Migration Sequencing

### Staging Stack (`docker-compose.staging.yml` + `docs/env.staging.example`)
1. Copy `docs/env.staging.example` to your staging host environment (inject real secrets from AWS SSM / Secrets Manager, never commit them).
2. Deploy with dedicated migration sequencing:
   ```bash
   docker compose -f docker-compose.yml -f docker-compose.staging.yml --profile fullstack up -d --build
   ```
   With local S3 emulation via MinIO:
   ```bash
   docker compose -f docker-compose.yml -f docker-compose.staging.yml --profile fullstack --profile s3 up -d --build
   ```

### Sequencing Guarantees
1. `postgres` becomes healthy first (`pg_isready`).
2. One-shot `migrate` service (`python -m scripts.migrate_with_lock`) acquires PostgreSQL advisory lock `391203`, runs `alembic upgrade head`, verifies `alembic_version == head`, releases the lock, and exits `0` (`restart: "no"`).
3. `backend` (running `uvicorn ... --proxy-headers` as non-root `appuser`) and `worker` (running `python -m app.worker` as non-root `appuser` with `stop_grace_period: 35s > WORKER_SHUTDOWN_GRACE_SECONDS=25.0`) start **only after** `migrate` exits `0`.
4. `web` (running production Next.js server as non-root `node`) starts once `backend` reports `/health/ready == 200`.

> [!IMPORTANT]
> Never run `alembic upgrade head` inside multi-replica API container entrypoints in staging or production. Always run `python -m scripts.migrate_with_lock` once per release before starting new application containers, and verify `python -m scripts.migrate_with_lock --check` in release health checks.

---

## 3. Live S3-Compatible Storage & Lifecycle Cleanup Verification

Run the automated S3 canary check (inside the backend container or operator shell with staging/prod env loaded):
```bash
python -m scripts.verify_deployment --check s3
```
What this proves end-to-end against live MinIO / AWS S3 / R2 / Spaces:
1. Canonical UUID canary key upload (`put_bytes`) succeeds under `MEDIA_S3_KEY_PREFIX`.
2. `HEAD` (`object_exists`) confirms durability and `GET` (`get_bytes`) matches SHA-256 digest.
3. `scan_objects_older_than` (`ListObjectsV2` paginated XML scan) discovers the canary key, confirming orphan/lifecycle cleanup capability works with real SigV4 signatures.
4. `delete_object` cleans up the canary key and confirms `object_exists == False` (leaving zero residual objects).

---

## 4. Stripe & SES Integration Verification

Run live credential & API verification without creating test orders or sending unsolicited customer emails:
```bash
python -m scripts.verify_deployment --check stripe --check ses
```
- **Stripe Check (`verify_stripe_integration`)**:
  - Fails fast if `APP_ENV=production` still uses `sk_test_`, `rk_test_`, or `pk_test_`, or if `STRIPE_WEBHOOK_SECRET` lacks `whsec_` prefix.
  - Executes read-only `GET /v1/balance` against `STRIPE_API_BASE_URL` and confirms live mode / valid authentication without logging secret keys.
  - Operators must additionally verify Stripe Dashboard webhook delivery for `payment_intent.succeeded`, `payment_intent.payment_failed`, and `charge.refunded` against `/api/v1/webhooks/stripe`.
- **SES Check (`verify_ses_integration`)**:
  - Signs `GET /v2/email/account` with AWS SigV4 (`SES_REGION`, `SES_ACCESS_KEY_ID`, `SES_SECRET_ACCESS_KEY`).
  - **Production (`APP_ENV=production`) Gate**: Mandatory (`FAIL` if `SES_ENABLED=false`, credentials invalid, `SendingEnabled=false`, or `ProductionAccessEnabled=false` sandbox mode). Sandbox exit must be approved by AWS before cutover.
  - **Staging (`APP_ENV=staging`) Behavior**: If `SES_ENABLED=true`, checks credentials + `SendingEnabled=true` and permits sandbox accounts (`ProductionAccessEnabled=false`) with explicit `ses_mode: "sandbox"` reporting (`verified recipients only`); if `SES_ENABLED=false`, returns optional `SKIP`.
  - Operators must verify domain SPF, DKIM, and DMARC records on `SES_FROM_EMAIL` domain prior to cutover.
- **Mandatory Go-Live Gate & CLI Exit Code Policy (`evaluate_exit_code`)**:
  - `MANDATORY_CHECKS_BY_ENV["production"]` requires `config`, `s3_storage`, `stripe`, `ses`, and `smoke_endpoints` to return `PASS`.
  - `verify_deployment` exits with code `1` whenever **any** check returns `FAIL` **or any mandatory check returns `SKIP`** (`SKIP` is permitted only for non-mandatory checks in non-production environments).

---

## 5. Security & Deployment Configuration Review Summary

| Area | Control Implemented | Where |
| :--- | :--- | :--- |
| **Container Least Privilege** | Backend drops root (`USER appuser`, UID `10001`); Web drops root (`USER node`). | [backend/Dockerfile](../backend/Dockerfile), [web/Dockerfile](../web/Dockerfile) |
| **Secret & Key Hygiene** | `APP_ENV=production` rejects dev secrets, local DB hosts/creds, HTTP origins, `*` wildcards in `TRUSTED_HOSTS`/`CORS_ALLOWED_ORIGINS`, local storage, missing `METRICS_AUTH_TOKEN`, `ENABLE_LOCAL_PAYMENT_SIMULATION=true`, and Stripe `sk_test_`/`rk_test_`/`pk_test_` keys or invalid `whsec_` secrets. | [backend/app/config.py](../backend/app/config.py) |
| **HTTP Security Headers** | API attaches `X-Content-Type-Options: nosniff`, `Referrer-Policy`, and `Cache-Control: no-store` on `/metrics`, disabling Swagger/OpenAPI docs in production. Web attaches `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy`, `Permissions-Policy`, and HSTS in production. | [backend/app/main.py](../backend/app/main.py), [web/next.config.ts](../web/next.config.ts) |
| **Recursive Log Redaction** | Backend JSON formatter and Next.js BFF logger recursively scrub sensitive keys and tokens across strings, dicts, arrays/lists, and tuples. | [backend/app/core/logging.py](../backend/app/core/logging.py), [web/src/lib/observability.ts](../web/src/lib/observability.ts) |
| **Timeout / Shutdown Alignment** | Worker `stop_grace_period: 35s` exceeds `WORKER_SHUTDOWN_GRACE_SECONDS=25.0`; `OUTBOX_LEASE_TTL_SECONDS=120` exceeds both `OUTBOX_EXECUTION_TIMEOUT_SECONDS=30.0` and shutdown grace. | [docker-compose.staging.yml](../docker-compose.staging.yml), [backend/app/worker.py](../backend/app/worker.py) |

---

## 6. Post-Deploy Smoke Tests & Rollback Procedures

### Automated Smoke Test Command
```bash
python -m scripts.verify_deployment \
  --check config \
  --check smoke \
  --api-url https://api.staging.grocerystore.example \
  --web-url https://shop.staging.grocerystore.example
```
Verifies:
- Configuration validation (`validate_production_integrations`) passes.
- `/health/live` returns `200` and echoes `X-Correlation-ID`.
- `/health/ready` returns `200` (DB connectivity + storage readiness).
- `/health/workers` returns `200` with `stale_workers == 0`.
- Unauthenticated `/metrics` returns `401`/`403`; bearer-authenticated `/metrics` returns `200`.
- Web `/api/health?deep=true` returns `200`.

### Rollback Procedures
1. **Feature / Ingestion Kill Switches (Zero-Downtime, Immediate)**:
   - Set `CATALOGUE_ENRICHMENT_ALLOW_EXTERNAL_IMAGES=false` and redeploy/restart API & worker to immediately halt external image downloads while keeping storefront browsing healthy.
   - Stop/scale worker to `0` safely via `SIGTERM`: outbox jobs stay durable in PostgreSQL `outbox_jobs` (`PENDING`/`PROCESSING`) and resume idempotently once the worker restarts after lease expiry (`<= 120s`).
2. **Application Rollback (Web, API, Worker)**:
   - Always check backward schema compatibility first: follow expand/contract for future migrations so previous N-1 app images continue working against head schema.
   - Re-tag/deploy previous known-good image tags (`web`, `backend`, `worker`), leaving database untouched when schema is backward compatible, then re-run `--check smoke`.
3. **Database Rollback (Only if Migration Broke Compatibility)**:
   - Take an immediate pre-rollback snapshot (`db_backup_restore backup`), pause traffic (API/Worker down), decide between forward-fix patch vs explicit `alembic downgrade -1` (never arbitrarily run `downgrade -1` if destructive data drop occurred) vs restoring the pre-deploy verified `.dump` (`db_backup_restore restore`) + WAL PITR to exact pre-cutover timestamp.

---

## 7. Production Go-Live Checklist (Explicit Pass / Fail Criteria)

Every gate below **must be `PASS`** before DNS / ALB traffic cutover:

| # | Gate | Verification Method | Pass Criterion | Fail Action |
| :--- | :--- | :--- | :--- | :--- |
| 1 | **CI Quality Gates** | GitHub Actions `L1`–`L3` on release commit | Zero failed/skipped jobs across Ruff, Mypy, Pytest unit/API, PostgreSQL integration (incl. backup/restore + Alembic cycle), OpenAPI drift, Vitest, Next build, and Playwright E2E. | Block release until green. |
| 2 | **Backup & Scratch Restore Drill** | `python -m scripts.db_backup_restore` + PITR check | Verified `.dump` + `.manifest.json` restores cleanly to scratch PostgreSQL 16 DB; `alembic_version == head`; `0` orphan payments; `0` negative balances; PITR WAL enabled with <= 5 min RPO. | Block cutover; fix backup/IAM/WAL before proceeding. |
| 3 | **Migration Sequencing** | `python -m scripts.migrate_with_lock` | Advisory-locked migration runs cleanly once; `migrate_with_lock --check` exits `0` (`current == head`) before API/worker containers accept traffic. | Halt deploy; investigate lock/migration error. |
| 4 | **Live S3 Storage & Lifecycle** | `python -m scripts.verify_deployment --check s3` | Exit `0` proving put, head, checksum-verified get, `ListObjectsV2` scan, and delete cleanup; bucket has Block Public Access + default encryption + prefix-scoped IAM. | Block cutover; fix bucket policy/IAM/CORS. |
| 5 | **Stripe Live Readiness** | `python -m scripts.verify_deployment --check stripe` + Dashboard | Exit `0` with `livemode == true`; `sk_live_`/`pk_live_`/`whsec_` active; `ENABLE_LOCAL_PAYMENT_SIMULATION=false`; webhook endpoint returns `200` on test ping. | Block cutover; switch keys/webhook secret. |
| 6 | **SES Production Readiness** | `python -m scripts.verify_deployment --check ses` + DNS | Exit `0` with `SendingEnabled == true` & `ProductionAccessEnabled == true`; SPF/DKIM/DMARC verified; `RECONCILIATION_ALERT_EMAIL` set & deliverable. | Block cutover until SES sandbox exit & DNS complete. |
| 7 | **Security & Network Config** | `verify_deployment --check config` + env audit | HTTPS enforced on `NEXT_PUBLIC_API_BASE_URL`, `APP_ORIGIN`, `CORS_ALLOWED_ORIGINS`, S3 URLs; explicit `TRUSTED_HOSTS` (zero `*`); `METRICS_AUTH_TOKEN` >= 32 chars; non-root Docker images (`appuser`/`node`). | Fix env vars / secrets immediately. |
| 8 | **Smoke & Worker Health** | `verify_deployment --check smoke` | `/health/live`, `/health/ready`, `/health/workers`, `/api/health?deep=true` all HTTP `200`; `stale_workers == 0`; `/metrics` rejects unauthenticated (`401`/`403`) & serves Prometheus text with token; `X-Correlation-ID` echoed. | Roll back / hold traffic from ALB target group. |
| 9 | **Rollback Rehearsed** | Staging dry-run | Previous N-1 container image + pre-deploy backup verified ready; on-call team confirms rollback runbook owner & communication channel. | Complete rehearsal in staging first. |
