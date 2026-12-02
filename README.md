# Irish Single-Store Grocery Commerce Platform

Production-grade modular monolithic grocery commerce platform for a single-store Irish retail startup (`EUR`, Home Delivery & Store Collection across iOS, Android, Customer Web, and Store Admin Portal).

## Stack Overview
- **Backend**: Python 3.12+, FastAPI, PostgreSQL 16, SQLAlchemy 2.x, Pydantic v2, Pytest, Ruff, Mypy
- **Customer Web & Admin Portal**: Next.js (App Router), React, TypeScript *(scheduled Task 1.5)*
- **Mobile Apps**: Flutter, Dart (iOS & Android) *(scheduled Task 1.5)*
- **Payments & Notifications**: Stripe (`EUR`), Firebase Cloud Messaging (FCM), AWS SES (`eu-west-1`)
- **Infrastructure**: Docker, GitHub Actions, AWS (`eu-west-1`, Dublin)

## Repository Structure
- [`backend/`](./backend/) — FastAPI modular monolith scaffold, configuration, health probes, and tests
- [`web/`](./web/) — Reserved for Next.js Customer Storefront & Admin Portal (Task 1.5)
- [`mobile/`](./mobile/) — Reserved for Flutter iOS & Android app (Task 1.5)
- [`scripts/`](./scripts/) — Reserved for OpenAPI client generation scripts (Task 1.5)
- [`docs/`](./docs/) — Phase 0 architecture, domain, database, API, and planning docs

## Local Developer Setup (Backend + PostgreSQL 16)

1. **Copy environment template**:
   ```bash
   cp .env.example .env
   ```

2. **Start PostgreSQL 16 via Docker Compose** (bound to `127.0.0.1:5432`):
   ```bash
   docker compose up -d postgres
   ```
   *(Note: Mailpit for local transactional email testing is intentionally deferred from Task 1.1 to Task 1.4 / Week 6 when password-reset emails and the `notifications` outbox are implemented.)*

3. **Create Python virtual environment and install dependencies**:
   ```bash
   cd backend
   python -m venv .venv
   # Windows PowerShell:
   .\.venv\Scripts\Activate.ps1
   # macOS / Linux:
   # source .venv/bin/activate
   pip install --upgrade pip
   pip install -e ".[dev]"
   ```

4. **Run FastAPI locally**:
   ```bash
   uvicorn app.main:app --reload
   ```
   - Liveness probe (no DB dependency): `GET http://localhost:8000/health/live`
   - Readiness probe (`SELECT 1` against PostgreSQL): `GET http://localhost:8000/health/ready`
   - *Production safeguard*: when `APP_ENV=production`, `APP_DEBUG` must be `false`, `DATABASE_URL` must be explicitly configured, and development credentials/local host defaults are rejected at startup.

5. **Run Quality Checks & Tests**:
   ```bash
   ruff check .
   ruff format --check .
   mypy app tests
   pytest -m "not integration"   # Unit & API tests (no live DB required)
   pytest                        # Full suite including PostgreSQL 16 connectivity test
   ```

## Phase 0 Architecture & Planning Documentation
All architecture, domain, database, API, and planning documents live in [`docs/`](./docs/):

- [Project Context](./docs/PROJECT_CONTEXT.md) — Business context, stakeholders, MVP vs. future scope, budget & timeline feasibility.
- [System Architecture](./docs/SYSTEM_ARCHITECTURE.md) — Modular monolith design, global lock ordering, concurrency & payment recovery, outbox SQL & reliability, financial integrity, GDPR/RBAC, repository layout.
- [Domain Model](./docs/DOMAIN_MODEL.md) — Entity relationships, order lifecycle state machine, and specifications across all 16 modules.
- [Database Design](./docs/DATABASE_DESIGN.md) — PostgreSQL 16 schema, constraints, webhook semantics, concurrent refund locking, and retention rules.
- [API Design](./docs/API_DESIGN.md) — REST `/api/v1` conventions, RBAC matrix, and complete endpoint inventory.
- [Acceptance Criteria](./docs/ACCEPTANCE_CRITERIA.md) — TDD workflow, CI gates, and Given/When/Then scenarios.
- [Implementation Plan](./docs/IMPLEMENTATION_PLAN.md) — Eight-week roadmap, blocker classification, MVP exclusions, and Phase 1 tasks.
- [Open Questions](./docs/OPEN_QUESTIONS.md) — Unresolved decisions classified into Development Blockers, MVP Scope Confirmations, and Production Launch Blockers.

## Branching & Workflow
All changes are developed on feature branches and merged via Pull Request into `main`.
