# Irish Single-Store Grocery Commerce Platform

Production-grade modular monolithic grocery commerce platform for a single-store Irish retail startup (`EUR`, Home Delivery & Store Collection across iOS, Android, Customer Web, and Store Admin Portal).

## Stack Overview
- **Backend**: Python 3.12+, FastAPI, PostgreSQL 16, SQLAlchemy 2.x, Alembic, Pydantic v2, Pytest, Ruff, Mypy
- **Customer Web & Admin Portal**: Next.js (App Router), React, TypeScript
- **Mobile Apps**: Flutter, Dart (iOS & Android)
- **Payments & Notifications**: Stripe (`EUR`), Firebase Cloud Messaging (FCM), AWS SES (`eu-west-1`)
- **Infrastructure**: Docker, GitHub Actions, AWS (`eu-west-1`, Dublin)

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
