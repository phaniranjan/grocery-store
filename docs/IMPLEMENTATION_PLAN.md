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

## 2. Classified Blocker Tracking

Local foundation, repository scaffolding, PostgreSQL schema/Alembic setup, and `auth` / `customers` TDD development (Week 1) are **not blocked** by production account setups or downstream tax decisions. Decisions are tracked in three explicit categories from [OPEN_QUESTIONS.md](./OPEN_QUESTIONS.md):

### Category A — Development Blockers (Required Before Affected Module Implementation)
| ID | Decision Needed | Owner | Required Before |
| :--- | :--- | :--- | :--- |
| **`OQ-01`** | **Irish DRS (Re-turn) deposit rules** (eligible SKUs, per-unit deposit amount, 0% VAT & non-discountable receipt rules) | Store Owner + Irish Tax Advisor | **Week 2** (Catalogue Pricing & Financial Math) |
| **`OQ-03`** | **Irish VAT categories & rounding method** (`LINE_LEVEL` vs `BUCKET_LEVEL`) | Irish Tax Advisor / Accountant | **Week 2** (Pricing/VAT & Reporting) |
| **`OQ-04`** | **Delivery fee VAT treatment** (`delivery_vat_mode`); checkout remains blocked (`tax_config_confirmed = FALSE`) until configured | Irish Tax Advisor / Accountant | **Week 3** (Checkout & Reporting) |
| **`OQ-09`, `OQ-10`, `OQ-11`, `OQ-12`, `OQ-14`** | Serviceable Eircode prefixes, fees/min order, slot capacities/pools, authenticated checkout policy | Store Owner | **Week 3** (Slots, Cart & Checkout) |
| **`OQ-06`, `OQ-07`, `OQ-08`** | Substitution price-delta policy, 15m hold TTL/late-webhook refund rule, cancellation cutoff | Store Owner + Tech Lead | **Week 4–5** (Checkout & Picking) |
| **`OQ-17`** | Delivery manifest PII masking retention window | Store Owner / DPO | **Week 6** (GDPR Automation) |

### Category B — MVP Scope Confirmations (Explicitly Excluded Features)
| ID | Confirmation Needed | Owner | Required Before |
| :--- | :--- | :--- | :--- |
| **`OQ-02`** | Confirm exclusion of alcohol / age-restricted items from MVP | Store Owner + Legal | **Week 2** |
| **`OQ-05`** | Confirm exclusion of complex variable-weight settlement (use fixed pre-packed items) | Store Owner + Tech Lead | **Week 2 / Week 4** |
| **`OQ-13`** | Confirm exclusion of live EPOS hardware sync (Admin Portal + CSV only) | Store Owner | **Week 2** |

### Category C — Production Launch Blockers (Parallel Ops Track — Do NOT Block Week 1 Dev)
| ID | Account / Setup Needed | Owner | Initiate By |
| :--- | :--- | :--- | :--- |
| **`OQ-15`** | Stripe Ireland KYB, AWS EU account, Apple Developer, Google Play Console, legal URLs | Store Owner | **Week 1 Day 1** |
| **`OQ-16`** | AWS SES sending domain verification & production access (`eu-west-1`) | Store Owner + Tech Ops | **Week 1** |

---

## 3. Eight-Week Delivery Roadmap

```mermaid
flowchart LR
    W1["Week 1<br/>Foundation, CI/CD,<br/>Auth, GDPR & Audit Base"] --> W2["Week 2<br/>Catalogue, Config VAT/DRS,<br/>Inventory & Admin Base"]
    W2 --> W3["Week 3<br/>Cart, Promo Split,<br/>Slots & Storefront Shell"]
    W3 --> W4["Week 4<br/>Idempotent Checkout,<br/>Lock Order, Stripe & Recovery"]
    W4 --> W5["Week 5<br/>Picking, Substitutions,<br/>Delivery & Collection"]
    W5 --> W6["Week 6<br/>Outbox, Concurrent Refunds,<br/>Reconciliation Runs & GDPR"]
    W6 --> W7["Week 7<br/>Security/RBAC Tests,<br/>E2E & Store Submissions"]
    W7 --> W8["Week 8<br/>UAT, Data Seeding,<br/>Production Launch"]
```

### Week 1 — Foundation, CI/CD, Auth & Security Core
- **Backend (TDD)**: Monorepo scaffolding, `docker-compose.yml` (PostgreSQL 16 in Task 1.1; Mailpit added in Task 1.4 when email reset/notifications begin), CI (`ruff`, `mypy --strict`, `pytest`), `UnitOfWork`, `Decimal` money/VAT/DRS core, Alembic baseline (`DATABASE_DESIGN.md` incl. append-only `audit_logs` trigger), `auth` & `customers` modules (Argon2id, JWT + refresh token family revocation, 30-min single-use password reset, RBAC, Eircode addresses).
- **Web & Mobile**: Next.js `(storefront)` + `(admin)` scaffold; Flutter app scaffold + OpenAPI client codegen (`scripts/generate-clients.sh`).
- **Exit Gate**: Security/authentication tests and all applicable CI tests pass.

### Week 2 — Catalogue, Configurable VAT, DRS & Inventory
- **Backend (TDD)**: `categories`, `catalogue`, `pricing_vat` (DB-configured `tax_categories` + `deposit_amount_eur` per-unit DRS semantics, no hardcoded tax rates), `inventory` (`inventory_movements`, safety-stock thresholds), PostgreSQL `pg_trgm` search, S3 presigned image upload, Admin CSV stock import.
- **Web & Mobile**: Admin Catalogue/VAT/Inventory UI; Customer browse, search, and product detail views.
- **Exit Gate**: Configurable Decimal VAT/DRS tests & catalogue search integration tests pass.

### Week 3 — Cart, Proportional Promos & Fulfilment Slots
- **Backend (TDD)**: `cart` (guest merge), `promotions` (largest-remainder proportional discount allocation excluding DRS/delivery), `slots` (generator, cutoff enforcement, `reserved_count <= max_orders`).
- **Web & Mobile**: Persistent cart, promo entry, Delivery vs Collection mode, Eircode validation, slot picker.
- **Exit Gate**: Concurrent slot booking tests & exact-cent discount apportionment tests pass.

### Week 4 — Idempotent Checkout, Global Lock Order, Stripe & Payment Recovery
- **Backend (TDD)**: `checkout`, `payments`, `orders`: `Idempotency-Key` (`IN_PROGRESS`/`COMPLETED`/conflict), global lock order (`orders → fulfilment_slots → inventory_items ORDER BY product_id ASC → stock_reservations`), `tax_config_confirmed` guard, two-phase checkout with compensating transaction on definitive Stripe rejection and hold preservation on uncertain status, deterministic `pi_create_{order_id}` PaymentIntent, `RECOVER_STALE_PAYMENTS` sweep, signed `/webhooks/stripe` with post-commit `processed_at` (`webhook_events`), expiry-vs-late-webhook auto-refund handler.
- **Web & Mobile**: Stripe Elements (Web) & `flutter_stripe` PaymentSheet with Apple Pay / Google Pay (Mobile).
- **Exit Gate**: All PostgreSQL concurrency, lock-ordering, idempotency, webhook, and payment failure/recovery tests (`AC-04`) pass.

### Week 5 — Picking, Substitutions, Delivery & Store Collection
- **Backend (TDD)**: Order finite state machine, picking & substitution recording, partial refund delta calculation, Delivery manifest/dispatch, Collection `pickup_code` staging/handover, customer self-cancellation under global lock order.
- **Admin & Customer UI**: Admin Picking/Packing board, Delivery manifest, Collection desk view; Customer order tracker & self-cancel.
- **Exit Gate**: Full `DELIVERY`, `COLLECTION`, and concurrent cancellation integration tests pass.

### Week 6 — Reliable Outbox, Concurrent Refunds, `reconciliation_runs` & GDPR
- **Backend (TDD)**: `outbox_jobs` worker (`SKIP LOCKED`, 30s timeout, 120s lease, exponential backoff up to 5 attempts, `DEAD_LETTER`, 60s lease reaper, stuck-job metrics), AWS SES + FCM dispatch, Admin manual refunds under `payments` row lock (`FOR UPDATE`), daily `RECONCILE_STRIPE` persisting to **`reconciliation_runs`**, `admin_reporting` (Daily Sales, Irish VAT Summary CSV), GDPR `DELETE /customers/me` anonymization preserving 6-year financial ledger.
- **Web & Mobile**: FCM device registration & deep links; Admin Reports, `reconciliation_runs`, and `DEAD_LETTER` inspection views; GDPR deletion UI.
- **Exit Gate**: Outbox lease recovery tests, concurrent refund tests, `reconciliation_runs` mismatch tests, and GDPR retention tests pass.

### Week 7 — Security Hardening, E2E & Mobile Store Submissions
- **Verification**: Full RBAC & append-only `audit_logs` security suite, Playwright E2E (Web + Admin), Flutter integration tests, peak-load test (5,000-customer evening simulation).
- **Release & Infra**: Production AWS (`eu-west-1`) provisioning + CloudWatch alerts (stuck/dead-lettered outbox jobs, `reconciliation_runs` mismatches, 5xx spikes); submit iOS (App Store Connect) & Android (Google Play Console) builds.
- **Exit Gate**: Zero critical/high defects; mobile builds submitted for review.

### Week 8 — Store UAT, Catalogue Onboarding & Go-Live
- **Onboarding & UAT**: Load live products, accountant-approved `tax_categories` & `store_settings` (`tax_config_confirmed = TRUE`), initial stock, Eircodes, and Week 1 slots; staff execute dry-run picking/substitution/refund drills.
- **Go-Live**: Switch Stripe to Live keys, run €1 live transaction + refund smoke test, cut over DNS, monitor logs & `reconciliation_runs` for 72 hours.

---

## 4. Risks to Delivery Timeline

| Risk ID | Risk Description | Likelihood | Impact | Mitigation |
| :--- | :--- | :--- | :--- | :--- |
| **R-01** | **Apple / Google Review or Stripe KYB Delay** | High | Critical | Start Category C accounts Week 1 Day 1; submit mobile builds Week 7; Next.js Customer Web serves as Day-1 launch channel if App Review lags. |
| **R-02** | **In-Store Walk-in Stock Drift (No EPOS Sync)** | High | High | Enforce safety-stock thresholds, fast CSV/Admin stock-takes, and clean substitution/auto-refund workflow. |
| **R-03** | **Late Category A Tax / DRS / Scope Decisions** | Medium | High | Keep local foundation decoupled in Week 1; enforce `tax_config_confirmed` DB guard so unapproved tax defaults cannot reach production. |
| **R-04** | **Scope Creep Beyond €20k / 8 Weeks** | High | Critical | Enforce MVP exclusion list (Section 1.2); defer any added requests to Phase 2. |

---

## 5. Recommended Phase 1 Tasks (Upon Approval)

1. **Task 1.1**: Scaffold monorepo (`backend/`, `web/`, `mobile/`), `docker-compose.yml` (PostgreSQL 16 only; Mailpit deferred to Task 1.4/Week 6 email workflows), and GitHub Actions (`ruff`, `mypy --strict`, `pytest`).
2. **Task 1.2**: Implement `app/core/` (`database.py`, `uow.py`, `money.py` configurable VAT/DRS & largest-remainder math, `security.py`, `exceptions.py`) with strong test coverage across:
   - Decimal financial calculations and VAT
   - Largest-remainder discount allocation
   - Inventory and slot invariants
   - Payment failure and recovery
   - Idempotency and webhook handling
   - Concurrent refund handling
   - Security and authentication
   - Outbox lease recovery
   *(All applicable CI tests must pass before merge.)*
3. **Task 1.3**: Author Alembic initial schema migration (`DATABASE_DESIGN.md`), including `outbox_jobs` lease/DLQ columns, `idempotency_keys` state machine, `stock_reservations` uniqueness, `webhook_events` post-commit tracking, `store_settings.tax_config_confirmed` guard, and append-only `audit_logs` trigger.
4. **Task 1.4**: Implement `auth` and `customers` modules via TDD (Argon2id, refresh family revocation, enumeration-safe password reset, RBAC, Eircode addresses, GDPR anonymization).
5. **Task 1.5**: Scaffold Next.js `(storefront)` + `(admin)` and Flutter app with OpenAPI client generation (`scripts/generate-clients.sh`).
