# Grocery Store Commerce Platform

Full-stack grocery e-commerce platform with a FastAPI + PostgreSQL 16 modular monolith (`backend/`), background outbox/reconciliation worker (`backend/app/worker.py`), Next.js 15 App Router storefront and admin BFF (`web/`), and Playwright end-to-end suite (`e2e/`).

## Repository Layout

```text
grocery-store/
├── backend/                  # FastAPI API, Alembic migrations, PostgreSQL models, Pytest suite
├── web/                      # Next.js 15 storefront + /admin operations UI + BFF API routes
├── e2e/                      # Playwright full-stack E2E suite (LOCAL_SIMULATED & mocked Stripe)
├── scripts/                  # Windows PowerShell setup/dev scripts + OpenAPI client export
├── docker-compose.yml        # PostgreSQL 16 (default) + optional `fullstack` container profile
├── .env.example              # Backend & PostgreSQL local environment template
└── web/.env.example          # Next.js storefront & BFF environment template
```

## Windows 11 Quickstart (Clean Machine)

### 1. Required System Dependencies

| Dependency | Version | Purpose | Windows Install Command |
| :--- | :--- | :--- | :--- |
| **Git** | 2.x+ | Repository clone | `winget install Git.Git` |
| **Python** | 3.12+ | FastAPI backend, Alembic, Pytest | `winget install Python.Python.3.12` |
| **Node.js (includes npm)** | 22 LTS | Next.js web app & Playwright | `winget install OpenJS.NodeJS.LTS` |
| **Docker Desktop** *(recommended)* | Current | PostgreSQL 16 container (`docker compose`) | `winget install Docker.DockerDesktop` |
| **PostgreSQL 16** *(alternative if no Docker)* | 16.x | Local database when not using Docker | `winget install PostgreSQL.PostgreSQL.16` |

Run the dependency doctor first to verify your machine:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\doctor.ps1
```

> If you install Node.js, Python, or Docker Desktop during setup, open a **new terminal** so updated `PATH` entries take effect. Docker Desktop must also be **running** before PostgreSQL can be started automatically.

### 2. One-Time Setup

Run once after cloning (safe and non-destructive if `.env`, `web/.env.local`, or database data already exist):

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1
```

What `setup.ps1` does:
1. Verifies Python `>= 3.12`, Node.js `>= 20` (`22 LTS` recommended), and `npm`.
2. Creates `.env` from `.env.example` and `web/.env.local` from `web/.env.example` **only if missing** (never overwrites existing developer configuration).
3. Creates `backend\.venv` and installs `backend` with `pip install -e ".[dev]"`.
4. Runs `npm ci` in `web/` and `e2e/`, and installs the Playwright Chromium browser (`npx playwright install chromium`).
5. Starts `postgres` via `docker compose up -d postgres` (if Docker is running and port `5432` is free) or connects to an already-running PostgreSQL 16 instance.
6. Runs `alembic upgrade head` and idempotent seed `python -m scripts.seed_local_dev`.

Useful flags:
- `-SkipE2E` — skip `e2e/` dependencies & Chromium download.
- `-RefreshCatalogue` — refresh seeded category/product metadata without overwriting inventory or store settings.
- `-SkipDbInit` — prepare Python/Node dependencies and `.env` files before PostgreSQL is started.

### 3. Starting and Stopping the Local Stack

Start PostgreSQL (if using Docker), ensure migrations/rolling slots are up to date, launch FastAPI (`127.0.0.1:8000`) and Next.js (`localhost:3000`), and wait for health checks:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1
```

Optional flags:
- `-WithWorker` — also start the outbox & notification background worker (`python -m app.worker`).
- `-ProdWeb` — build and serve `web` in `NODE_ENV=production` mode (requires a non-default >=32-char `WEB_SESSION_SECRET` and HTTPS for `Secure`/`__Host-` cookies).
- `-SkipDbMigrations` — skip `alembic upgrade head` and `seed_local_dev` on repeat restarts.

Stop running app processes cleanly (preserving database state):

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\stop.ps1
```

Add `-StopPostgres` if you also want to stop the Compose `postgres` container (volumes remain intact):

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\stop.ps1 -StopPostgres
```

### 4. Running Multiple Worktrees Simultaneously

To run a second worktree alongside the default ports (`5432` / `8000` / `3000`):

1. In the second worktree's `.env`, set unique ports and keep `DATABASE_URL` synchronized with `POSTGRES_PORT`:
   ```dotenv
   POSTGRES_PORT=5433
   DATABASE_URL=postgresql+asyncpg://grocery_user:grocery_dev_password@localhost:5433/grocery_store
   BACKEND_PORT=8001
   WEB_PORT=3001
   # Optional if both worktrees share the same folder name:
   COMPOSE_PROJECT_NAME=grocery-store-wt2
   ```
2. In the second worktree's `web/.env.local`, align `NEXT_PUBLIC_API_BASE_URL=http://localhost:8001`, `API_BASE_URL=http://127.0.0.1:8001`, and `APP_ORIGIN=http://localhost:3001` (note `.\scripts\start.ps1` also aligns child web env vars automatically when `BACKEND_PORT`/`WEB_PORT` or `-BackendPort`/`-WebPort` are set).
3. Run `.\scripts\setup.ps1` and `.\scripts\start.ps1` in the second worktree. Each worktree tracks its own `.local\runtime.json` PIDs and Compose project without interfering with the other.

### 5. Local URLs, Health Checks, and Seeded Accounts

- **Storefront**: http://localhost:3000
- **Admin Login**: http://localhost:3000/admin/login
- **Frontend Health (Shallow)**: http://localhost:3000/api/health
- **Frontend Health (Deep + Backend Readiness)**: http://localhost:3000/api/health?deep=true
- **Backend Live / Ready**: http://127.0.0.1:8000/health/live and http://127.0.0.1:8000/health/ready
- **Backend Swagger Docs**: http://127.0.0.1:8000/docs (automatically disabled when `APP_ENV=production`)

Seeded local accounts (from `backend/scripts/seed_local_dev.py`, `APP_ENV=local` only):
- **Customer**: `customer@local.grocerystore.ie` / `CustomerLocal123!`
- **Store Manager**: `manager@local.grocerystore.ie` / `ManagerLocal123!`

Local simulated checkout & security safeguards:
- `.env.example` enables `ENABLE_LOCAL_PAYMENT_SIMULATION=true` (strictly restricted by `backend/app/config.py` to `APP_ENV=local` with empty `STRIPE_SECRET_KEY`), allowing end-to-end local checkout without Stripe credentials.
- `MEDIA_STORAGE_BACKEND=local` (`LocalMediaStorageProvider`) is strictly for local development and tests; `staging` and `production` enforce persistent S3-compatible storage (`MEDIA_STORAGE_BACKEND=s3`, `S3MediaStorageProvider`) with lifecycle cleanup capability at API and worker startup.
- In `production`, `Settings` enforces non-dev database credentials, `DB_SSL_REQUIRED=true` (unless explicitly overridden), connection pool budget limits, strict `CORS_ALLOWED_ORIGINS` / `TRUSTED_HOSTS` / `TRUSTED_PROXY_IPS`, Stripe secret/webhook configuration, `SES_ENABLED=true` (unless `ALLOW_DISABLED_EMAIL_IN_PRODUCTION=true` is explicitly set), and Google service-account JSON (`FCM_SERVICE_ACCOUNT_JSON`) when push is enabled. See [docs/DEPLOYMENT_AND_MEDIA_OPERATIONS.md](./docs/DEPLOYMENT_AND_MEDIA_OPERATIONS.md) and [docs/env.production.example](./docs/env.production.example).
- Next.js BFF emits per-request nonced `Content-Security-Policy` headers via `web/src/middleware.ts` and only forwards `X-Forwarded-For` / `X-Real-IP` when `CSRF_TRUST_PROXY=true` and `CSRF_TRUSTED_HOSTS` are configured (paired with `TRUSTED_PROXY_IPS` on FastAPI).

## Alternative: Full Containerized Stack (`docker compose`)

By default, `docker compose up -d` starts only `postgres` so you can develop FastAPI and Next.js natively with hot reload. To run the full local development stack inside containers (`postgres`, `backend`, `worker`, `web` sharing a persistent `media_data` volume):

```powershell
docker compose --profile fullstack up -d --build
```

To include an optional local S3-compatible `minio` container for testing `MEDIA_STORAGE_BACKEND=s3` workflows, add `--profile s3` (see [docs/DEPLOYMENT_AND_MEDIA_OPERATIONS.md](./docs/DEPLOYMENT_AND_MEDIA_OPERATIONS.md)).

All services include healthchecks (`pg_isready`, `/health/ready`, `/tmp/worker.heartbeat`, `/api/health`).

## Running Quality Checks & Tests

**Backend (Python 3.12+ venv):**

```powershell
cd backend
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m ruff format --check .
.\.venv\Scripts\python.exe -m mypy app tests alembic
.\.venv\Scripts\python.exe -m pytest -m "unit or api"   # Offline (no PostgreSQL required)
.\.venv\Scripts\python.exe -m pytest                    # Full suite (requires PostgreSQL 16)
```

**Frontend (Node 22+):**

```powershell
cd web
npm run lint
npm run typecheck
npm test
npm run build
```

**Playwright E2E (requires PostgreSQL 16 + Chromium):**

```powershell
cd e2e
npx playwright test
```

Playwright `global-setup.ts` runs Alembic migrations and `python -m scripts.seed_local_dev --refresh-catalogue`, starts the fake Stripe mock server (`8002`), simulated + mocked-Stripe FastAPI servers (`8000` / `8001`), and Next.js storefront servers (`3000` / `3001`), and executes both `local-simulated-chromium` and `stripe-mocked-chromium` projects.

## Database Migrations & Seeding Notes

- Migrations are managed in `backend/alembic/` (`alembic upgrade head`).
- `python -m scripts.seed_local_dev` is non-destructive (`ON CONFLICT DO NOTHING`) for store tax settings, user accounts, addresses, inventory quantities, and rolling 3-day delivery/collection slots, and is safe to run repeatedly.
- Pass `--refresh-catalogue` if you want to refresh seeded category/product copy without altering inventory counts.

## CI & Branch Protection

Pull requests run `.github/workflows/ci-pr.yml` using `scripts/ci/select_tests.py` across three PR levels, plus scheduled/main full regression:

- **L1 (`ci-l1-gate`)**: Fast static checks, linting, type checks, unit/API/Vitest suites, Next.js build, and OpenAPI drift check (skipped on docs-only PRs).
- **L2 (`ci-l2-gate`)**: Change-aware PostgreSQL 16 integration tests and Alembic upgrade/downgrade verification when schema/migrations change.
- **L3 (`ci-l3-gate`)**: Targeted sharded Playwright E2E specs when frontend, BFF, or critical backend domains change.
- **L4 (`.github/workflows/ci-nightly.yml`)**: Full backend, frontend, PostgreSQL integration, and Playwright regression on `main` pushes and the nightly schedule.

The `main` branch repository ruleset requires pull requests with resolved review threads and passing `ci-l1-gate`, `ci-l2-gate`, and `ci-l3-gate` status checks before merge.

