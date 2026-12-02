# Eight-Week Implementation Plan & Feasibility Review

## 1. Budget, Timeline & MVP Scope Protection (€15k–€25k / 8 Weeks)

### 1.1 Realistic Feasibility Assessment
Delivering **Backend (FastAPI + PostgreSQL) + Customer Web (Next.js) + Admin Portal (Next.js) + iOS & Android Apps (Flutter)** in **8 weeks** within **€15,000–€25,000** (midpoint **€20,000**) is feasible **only** with strict scope protection:

- **Target Effort**: ~360–440 engineering hours total.
- **Cost & Schedule Enablers**:
  1. Modular monolith (zero microservice infrastructure or distributed-transaction tax).
  2. Single `web/` Next.js app using App Router route groups `(storefront)` + `(admin)` with shared shadcn/ui components.
  3. Automated TypeScript & Dart client generation from FastAPI OpenAPI 3.1.
  4. Managed AWS services (`eu-west-1` RDS PostgreSQL, ECS Fargate, S3/CloudFront, SES) + Stripe + FCM.

### 1.2 Explicit MVP Exclusions (Scope Guardrail)
The following capabilities are **explicitly excluded from the 8-week MVP** and require formal change control (or Phase 2 scheduling):
1. **Multi-store support** (single physical store only).
2. **Marketplace functionality** (single merchant; no third-party vendors/payouts).
3. **Advanced promotional campaigns** (no BOGOF, multi-buy "3 for €5", bundles, or loyalty points — percentage/fixed promo codes only).
4. **EPOS hardware integration** (no live till/POS sync, scanner drivers, or receipt printer SDKs).
5. **Native driver application** (no driver mobile app or live GPS van tracking — Admin Portal manifest + status updates only).
6. **Complex variable-weight settlement** (no Stripe manual-capture + post-weighing delta settlement in MVP; fixed pre-packed prices unless `OQ-05` is explicitly approved with scope trade-off).
7. **Alcohol sales** (no Minimum Unit Pricing, restricted-hours checkout gates, or 18+ verification unless explicitly confirmed in `OQ-02`).

---

## 2. Phase 1 Prerequisites & Remaining Blockers

Before Phase 1 implementation begins, the following blockers from [OPEN_QUESTIONS.md](./OPEN_QUESTIONS.md) must be resolved by their respective owners:

| Blocker | Decision Needed | Owner | Impact If Unresolved |
| :--- | :--- | :--- | :--- |
| **`OQ-02`** | Alcohol / age-restricted sales at MVP launch (Yes/No) | Store Owner + Legal | MUP engine, delivery window restrictions, 18+ verification scope. |
| **`OQ-03` & `OQ-04`** | Irish VAT categories, line-vs-bucket rounding, delivery fee VAT treatment | Irish Tax Advisor / Accountant | Configurable `tax_categories` & `store_settings` rules for pricing/reporting. |
| **`OQ-05`** | Variable-weight items: Pre-packed fixed price (MVP default) vs Stripe manual-capture | Store Owner + Tech Lead | Checkout PaymentIntent `capture_method` & picking reconciliation flow. |
| **`OQ-13`** | Confirm no live EPOS hardware sync in MVP | Store Owner | Inventory management workflow & safety-stock operations. |
| **`OQ-15`** | Initiate Apple Developer, Google Play, Stripe Ireland KYB, AWS EU accounts & legal URLs | Store Owner | 1–2 week external verification directly threatens Week 7–8 launch. |

---

## 3. Eight-Week Delivery Roadmap

```mermaid
flowchart LR
    W1["Week 1<br/>Foundation, CI/CD,<br/>Auth, GDPR & Audit Base"] --> W2["Week 2<br/>Catalogue, Config VAT,<br/>Inventory & Admin Base"]
    W2 --> W3["Week 3<br/>Cart, Promo Split,<br/>Slots & Storefront Shell"]
    W3 --> W4["Week 4<br/>Idempotent Checkout,<br/>Locks, Stripe & Crash Recovery"]
    W4 --> W5["Week 5<br/>Picking, Substitutions,<br/>Delivery & Collection"]
    W5 --> W6["Week 6<br/>Reliable Outbox, Refunds,<br/>Reconciliation & VAT CSV"]
    W6 --> W7["Week 7<br/>Security/RBAC Tests,<br/>E2E & Store Submissions"]
    W7 --> W8["Week 8<br/>UAT, Data Seeding,<br/>Production Launch"]
```

### Week 1 — Foundation, CI/CD, Auth & Security Core
- **Backend (TDD)**: Monorepo scaffolding, `docker-compose.yml` (PostgreSQL 16 + Mailpit), CI (`ruff`, `mypy --strict`, `pytest`), `UnitOfWork`, `Decimal` money/VAT core, Alembic baseline (`DATABASE_DESIGN.md` incl. append-only `audit_logs` trigger), `auth` & `customers` modules (Argon2id, JWT + refresh token family revocation, 30-min single-use password reset, RBAC, Eircode addresses).
- **Web & Mobile**: Next.js `(storefront)` + `(admin)` scaffold; Flutter app scaffold + OpenAPI client codegen (`scripts/generate-clients.sh`).
- **Exit Gate**: Auth, refresh reuse revocation, password reset enumeration, and RBAC security tests green.

### Week 2 — Catalogue, Configurable VAT & Inventory
- **Backend (TDD)**: `categories`, `catalogue`, `pricing_vat` (DB-configured `tax_categories`, no hardcoded rates), `inventory` (`inventory_movements`, safety-stock thresholds), PostgreSQL `pg_trgm` search, S3 presigned image upload, Admin CSV stock import.
- **Web & Mobile**: Admin Catalogue/VAT/Inventory UI; Customer browse, search, and product detail views.
- **Exit Gate**: Configurable VAT extraction unit tests & catalogue search integration tests green.

### Week 3 — Cart, Proportional Promos & Fulfilment Slots
- **Backend (TDD)**: `cart` (guest merge), `promotions` (largest-remainder proportional discount allocation excluding DRS/delivery), `slots` (generator, cutoff enforcement, `reserved_count <= max_orders`).
- **Web & Mobile**: Persistent cart, promo entry, Delivery vs Collection mode, Eircode validation, slot picker.
- **Exit Gate**: Concurrent slot booking tests & exact-cent discount apportionment tests green.

### Week 4 — Idempotent Checkout, Concurrency Locks & Stripe
- **Backend (TDD)**: `checkout`, `payments`, `orders`: `Idempotency-Key` (`IN_PROGRESS`/`COMPLETED`/conflict), ordered `SELECT ... FOR UPDATE` (`ORDER BY product_id ASC`), 15-min `stock_reservations`, deterministic `pi_create_{order_id}` PaymentIntent, signed `/webhooks/stripe` deduplication (`webhook_events`), reservation expiry-vs-late-webhook auto-refund handler.
- **Web & Mobile**: Stripe Elements (Web) & `flutter_stripe` PaymentSheet with Apple Pay / Google Pay (Mobile).
- **Exit Gate**: All **6 inventory/payment concurrency & crash-recovery acceptance tests** (`AC-04`) pass against live PostgreSQL.

### Week 5 — Picking, Substitutions, Delivery & Store Collection
- **Backend (TDD)**: Order finite state machine, picking & substitution recording, partial refund delta calculation, Delivery manifest/dispatch, Collection `pickup_code` staging/handover, customer self-cancellation before `cutoff_at`.
- **Admin & Customer UI**: Admin Picking/Packing board, Delivery manifest, Collection desk view; Customer order tracker & self-cancel.
- **Exit Gate**: Full `DELIVERY` and `COLLECTION` lifecycle integration tests green.

### Week 6 — Reliable Outbox, Refunds, Reconciliation & GDPR
- **Backend (TDD)**: `outbox_jobs` worker (`SKIP LOCKED`, 30s timeout, 120s lease, exponential backoff up to 5 attempts, `DEAD_LETTER`, lease reaper, stuck-job metrics), AWS SES + FCM dispatch, Admin manual refunds, daily `RECONCILE_STRIPE` job, `admin_reporting` (Daily Sales, Irish VAT Summary CSV), GDPR `DELETE /customers/me` anonymization preserving 6-year financial ledger.
- **Web & Mobile**: FCM device registration & deep links; Admin Reports/Reconciliation/Dead-Letter views; GDPR deletion UI.
- **Exit Gate**: Outbox backoff/lease-reaper tests, reconciliation mismatch tests, and GDPR retention tests green.

### Week 7 — Security Hardening, E2E & Mobile Store Submissions
- **Verification**: Full RBAC & append-only `audit_logs` security suite, Playwright E2E (Web + Admin), Flutter integration tests, peak-load test (5,000-customer evening simulation).
- **Release & Infra**: Production AWS (`eu-west-1`) provisioning + CloudWatch alerts (stuck/dead-lettered outbox jobs, reconciliation mismatches, 5xx spikes); submit iOS (App Store Connect) & Android (Google Play Console) builds.
- **Exit Gate**: Zero critical/high defects; mobile builds submitted for review.

### Week 8 — Store UAT, Catalogue Onboarding & Go-Live
- **Onboarding & UAT**: Load live products, verified `tax_categories`, initial stock, Eircodes, and Week 1 slots; staff execute dry-run picking/substitution/refund drills.
- **Go-Live**: Switch Stripe to Live keys, run €1 live transaction + refund smoke test, cut over DNS, monitor logs & reconciliation for 72 hours.

---

## 4. Risks to Delivery Timeline

| Risk ID | Risk Description | Likelihood | Impact | Mitigation |
| :--- | :--- | :--- | :--- | :--- |
| **R-01** | **Apple / Google Review or Stripe KYB Delay** | High | Critical | Start accounts Week 1 Day 1; submit mobile builds Week 7; Next.js Customer Web serves as Day-1 launch channel if App Review lags. |
| **R-02** | **In-Store Walk-in Stock Drift (No EPOS Sync)** | High | High | Enforce safety-stock thresholds, fast CSV/Admin stock-takes, and clean substitution/auto-refund workflow. |
| **R-03** | **Unconfirmed Tax / Variable-Weight Rules** | Medium | High | Freeze tax/weight decisions via `PHASE-1 BLOCKERS` before coding pricing/checkout; keep tax rules DB-configurable. |
| **R-04** | **Scope Creep Beyond €20k / 8 Weeks** | High | Critical | Enforce MVP exclusion list (Section 1.2); defer any added requests to Phase 2. |

---

## 5. Recommended Phase 1 Tasks (Upon Approval)

1. **Task 1.1**: Scaffold monorepo (`backend/`, `web/`, `mobile/`), `docker-compose.yml`, and GitHub Actions (`ruff`, `mypy`, `pytest`).
2. **Task 1.2**: Implement `app/core/` (`database.py`, `uow.py`, `money.py` configurable VAT & largest-remainder math, `security.py`, `exceptions.py`) with 100% unit test coverage.
3. **Task 1.3**: Author Alembic initial schema migration (`DATABASE_DESIGN.md`), including `outbox_jobs` lease/DLQ columns, `idempotency_keys` state machine, and append-only `audit_logs` trigger.
4. **Task 1.4**: Implement `auth` and `customers` modules via TDD (Argon2id, refresh family revocation, enumeration-safe password reset, RBAC, Eircode addresses, GDPR anonymization).
5. **Task 1.5**: Scaffold Next.js `(storefront)` + `(admin)` and Flutter app with OpenAPI client generation (`scripts/generate-clients.sh`).
