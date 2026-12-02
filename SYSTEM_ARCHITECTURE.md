# System Architecture — Grocery Commerce Platform

## 1. Architectural Style & Core Principles

The platform adopts a **Modular Monolith** architecture deployed in AWS (`eu-west-1`, Dublin). Given a single physical store, 500–5,000 customers, an 8-week timeline, and a €15,000–€25,000 budget, a modular monolith provides strict domain boundaries and ACID transactional integrity without the latency, serialization overhead, distributed-transaction complexity, or DevOps cost of microservices.

### 1.1 Explicit MVP Scope Protection (Exclusions)
To protect the 8-week timeline and €20,000 target budget, the MVP architecture **explicitly excludes**:
1. **Multi-store support** (single store singleton; no multi-warehouse inventory routing).
2. **Marketplace functionality** (single merchant only; no third-party sellers or split payouts).
3. **Advanced promotional campaigns** (no BOGOF, multi-buy "3 for €5", category-bundle rules, or loyalty points — percentage/fixed promo codes only).
4. **EPOS hardware integration** (no live till/POS sync, barcode scanner SDKs, or receipt printer drivers — CSV import/export + Admin Portal only).
5. **Native driver application** (no driver mobile app or live GPS tracking — Admin Portal delivery manifest + status transitions only).
6. **Complex variable-weight settlement** (no Stripe manual-capture + post-weighing delta settlement in MVP unless explicitly approved via `OQ-05` with scope trade-off; pre-packed fixed prices by default).
7. **Alcohol sales** (no Minimum Unit Pricing engine, restricted-hours checkout gates, or 18+ ID verification workflows unless explicitly confirmed via `OQ-02`).

### 1.2 Mandatory Layered Architecture

Every backend vertical module strictly follows this dependency direction:

```text
API Layer (FastAPI Routers, Pydantic Schemas, Auth Dependencies)
   │
   ▼
Domain Services (Use Cases, Transaction Boundaries, Business Rules, Decimal Math)
   │
   ▼
Repositories (SQLAlchemy 2.x Queries, Persistence Mapping — NO commits!)
   │
   ▼
SQLAlchemy 2.x ORM / Core ──► PostgreSQL 16
```

### 1.3 Non-Negotiable Architecture Rules

1. **Repositories Never Commit**: Repositories perform `add()`, `delete()`, `execute()`, and `flush()` (only when generated primary keys are needed within a transaction). They never call `commit()` or `rollback()`.
2. **Services Own Transaction Boundaries**: Domain services coordinate a `UnitOfWork` (wrapping an async SQLAlchemy `AsyncSession`) so multi-repository mutations succeed or roll back atomically.
3. **Exact `Decimal` Arithmetic**: All monetary, tax, discount, and weight calculations use Python `decimal.Decimal`. Floating-point (`float`) is strictly prohibited.
4. **Database-Enforced Integrity**: Foreign keys, `NOT NULL`, `UNIQUE`, and `CHECK` constraints enforce invariants at the storage engine level.
5. **Framework Isolation**: Domain services and domain exceptions do not import FastAPI (`Request`, `Response`, `HTTPException`, `Depends`).
6. **Idempotent Payments & Verified Webhooks**: Checkout/refund mutations enforce DB-backed `Idempotency-Key` locking; Stripe webhooks verify `Stripe-Signature` on raw bytes and deduplicate via `webhook_events`.
7. **Auditable State Transitions**: Order status transitions, inventory movements, pricing/VAT changes, refunds, and admin writes append immutable audit records.
8. **No Unnecessary Abstractions**: Avoid generic repository frameworks, Kafka/RabbitMQ, or CQRS DB splits. Async jobs use PostgreSQL `outbox_jobs` with `SELECT ... FOR UPDATE SKIP LOCKED`.

---

## 2. High-Level System Architecture

```mermaid
flowchart TB
    subgraph Clients["Client Touchpoints"]
        Mobile["Flutter Mobile App<br/>(iOS & Android)"]
        Web["Next.js Customer Web<br/>(SSR + Responsive UI)"]
        Admin["Next.js Admin Portal<br/>(Operations, Picking, Reporting)"]
    end

    subgraph AWS["AWS Cloud (eu-west-1 — Dublin, Ireland)"]
        CF["CloudFront CDN + WAF"]
        ALB["Application Load Balancer<br/>(TLS 1.3)"]

        subgraph Compute["Application Runtime (Docker / ECS Fargate or EC2)"]
            API["FastAPI Modular Monolith<br/>(Gunicorn + Uvicorn Workers)"]
            Worker["Outbox & Reaper Worker<br/>(SKIP LOCKED Polling + Lease Recovery)"]
        end

        subgraph Data["Managed Data & Storage"]
            RDS[("Amazon RDS PostgreSQL 16<br/>(Multi-AZ / Automated PITR Backups)")]
            S3["Amazon S3<br/>(Product Images & Reports)"]
        end
    end

    subgraph External["External Managed Services"]
        Stripe["Stripe API<br/>(EUR PaymentIntents, Refunds, Webhooks)"]
        FCM["Firebase Cloud Messaging<br/>(Push Notifications)"]
        SES["Amazon SES (eu-west-1)<br/>(Transactional Email)"]
    end

    Mobile -->|HTTPS REST + JWT| ALB
    Web -->|HTTPS| CF
    Admin -->|HTTPS| CF
    CF --> ALB
    Web -->|SSR / API Calls| ALB
    Admin -->|API Calls| ALB
    CF --> S3

    ALB --> API
    API -->|SQLAlchemy 2.x Async| RDS
    Worker -->|SKIP LOCKED Polling| RDS
    API -->|Presigned Upload / Read| S3

    API -->|PaymentIntent / Refund| Stripe
    Stripe -->|Signed Webhook HTTPS| ALB
    Worker -->|Push| FCM
    Worker -->|Email| SES
```

---

## 3. Modular Monolith Internal Architecture

Within the single FastAPI codebase, domain modules are isolated under `app/modules/<module_name>/` with explicit service interfaces. Cross-module calls occur **only** via service interfaces.

```mermaid
flowchart LR
    API["API Layer<br/>(app/api/v1/*)"]

    subgraph Core["Shared Kernel (app/core/)"]
        UOW["UnitOfWork / DB Session"]
        Money["Money, Decimal & VAT Math"]
        AuthCtx["Security / JWT / RBAC"]
        Outbox["Transactional Outbox"]
    end

    subgraph Modules["Domain Modules (app/modules/)"]
        Auth["auth"]
        Cust["customers"]
        Cat["catalogue & categories"]
        Price["pricing_vat"]
        Inv["inventory"]
        Cart["cart"]
        Promo["promotions"]
        Slots["slots"]
        Checkout["checkout"]
        Orders["orders"]
        Pay["payments"]
        Fulfil["delivery & collection"]
        Notif["notifications"]
        Admin["admin_reporting"]
    end

    API --> Modules
    Modules --> Core
    Checkout --> Cart
    Checkout --> Inv
    Checkout --> Price
    Checkout --> Promo
    Checkout --> Slots
    Checkout --> Orders
    Checkout --> Pay
    Orders --> Inv
    Orders --> Pay
    Orders --> Fulfil
    Orders --> Notif
    Admin --> Orders
    Admin --> Cat
    Admin --> Inv
    Admin --> Pay
```

---

## 4. Inventory Concurrency, Idempotency & Payment Failure Recovery

### 4.1 Atomic Checkout & Concurrency Control
```mermaid
sequenceDiagram
    autonumber
    actor Customer
    participant App as Mobile / Web Client
    participant API as FastAPI Checkout API
    participant Svc as CheckoutService (UoW)
    participant DB as PostgreSQL
    participant Stripe as Stripe API

    Customer->>App: Tap "Pay Now" (Idempotency-Key: uuid)
    App->>API: POST /api/v1/checkout/confirm
    API->>Svc: confirm_checkout(user_id, payload, idempotency_key)

    Note over Svc,DB: Phase A — Idempotency Gate & Atomic Hold (Tx1)
    Svc->>DB: BEGIN TRANSACTION
    Svc->>DB: INSERT idempotency_keys (status='IN_PROGRESS') ON CONFLICT DO NOTHING
    alt Key already COMPLETED with same hash
        DB-->>Svc: Return cached status + response_body (no side effects)
    else Key IN_PROGRESS concurrently
        Svc-->>App: 409 IDEMPOTENCY_IN_PROGRESS
    else Key reused with different payload hash
        Svc-->>App: 422 IDEMPOTENCY_KEY_CONFLICT
    end
    Svc->>DB: Lock fulfilment_slot FOR UPDATE (verify capacity & cutoff)
    Svc->>DB: Lock inventory_items FOR UPDATE ORDER BY product_id ASC
    Svc->>DB: Verify available_qty >= requested_qty; create Order (PENDING_PAYMENT)
    Svc->>DB: Create StockReservation (ACTIVE, expires_at = now + 15m)
    Svc->>DB: Increment slot.reserved_count & inventory.reserved_qty
    Svc->>DB: COMMIT Tx1

    Note over Svc,Stripe: Phase B — External PaymentIntent (Deterministic Stripe Key)
    Svc->>Stripe: PaymentIntent.create(amount_cents, eur, idempotency_key="pi_create_"+order_id, metadata={order_id})
    alt Stripe API Failure
        Svc->>DB: Tx_Rollback: Release StockReservation, decrement slot/inventory, Order=CANCELLED, clear IN_PROGRESS key
        Svc-->>App: 502 PAYMENT_PROVIDER_UNAVAILABLE
    end

    Note over Svc,DB: Phase C — Persist Payment & Complete Idempotency (Tx2)
    Svc->>DB: BEGIN Tx2: Upsert Payment(REQUIRES_PAYMENT), update idempotency_keys(COMPLETED, 201, body)
    Svc->>DB: COMMIT Tx2
    Svc-->>App: 201 Created {order_id, client_secret}
```

### 4.2 Handling the Six Critical Concurrency & Failure Scenarios

| Scenario | Deterministic System Behavior |
| :--- | :--- |
| **1. Concurrent checkout for last available stock** | All checkout transactions acquire row locks on `inventory_items` strictly ordered by `product_id ASC` using `SELECT ... FOR UPDATE`. The first transaction reserves the unit (`reserved_qty` incremented) and commits; subsequent transactions see `on_hand_qty - reserved_qty < requested` and fail cleanly with `409 INSUFFICIENT_STOCK`. DB `CHECK (reserved_qty <= on_hand_qty)` acts as a hard safety net. |
| **2. Concurrent booking for last delivery slot** | Checkout locks the target `fulfilment_slots` row with `SELECT ... FOR UPDATE` before order creation. Only one transaction can increment `reserved_count` up to `max_orders`; concurrent contenders fail with `409 SLOT_FULL`, backed by DB `CHECK (reserved_count <= max_orders)`. |
| **3. Reservation expiry during payment processing** | Background reaper claims expired `PENDING_PAYMENT` reservations (`expires_at < now()`), locks the `orders` row `FOR UPDATE SKIP LOCKED`, cancels the Stripe `PaymentIntent` (`stripe.PaymentIntent.cancel`), marks reservations `EXPIRED`, decrements `inventory.reserved_qty` and `slot.reserved_count`, and sets `order.status = 'CANCELLED'`. **If Stripe reports the PaymentIntent already succeeded** (or a `payment_intent.succeeded` webhook arrives after the order was already marked `CANCELLED` due to expiry), the webhook handler **never** resurrects an unreserved order (preventing overselling); instead, it immediately triggers a full automatic Stripe refund (`reason='EXPIRED_RESERVATION_LATE_PAYMENT'`), records an audit/alert event, and notifies the customer. |
| **4. Duplicate payment webhook delivery** | `POST /api/v1/webhooks/stripe` verifies `Stripe-Signature` against raw request bytes, then inside the transaction attempts `INSERT INTO webhook_events (stripe_event_id, ... ) ON CONFLICT (stripe_event_id) DO NOTHING`. If 0 rows inserted, the event was already processed and the endpoint returns `200 OK` immediately without touching order state, stock, or outbox jobs. |
| **5. Application failure after successful payment** | **Client disconnect after paying**: Customer completes 3DS2 on Stripe and loses connectivity before the UI updates; Stripe's asynchronous `payment_intent.succeeded` webhook is authoritative and confirms the order independently of the client.<br>**API crash between Stripe `PaymentIntent.create` and Tx2 DB save**: Because `Order` (`PENDING_PAYMENT`) was committed in Tx1 and Stripe was called with deterministic `idempotency_key=f"pi_create_{order_id}"` + `metadata={"order_id": str(order_id)}`: (a) client retry receives the exact same `PaymentIntent` from Stripe, or (b) if customer already paid, the incoming `payment_intent.succeeded` webhook resolves `order_id` from `metadata`, upserts the `payments` row, commits reservations, and confirms the order. |
| **6. Checkout retries using same `Idempotency-Key`** | Tx1 inserts `(user_id, endpoint, key, request_hash, status='IN_PROGRESS')` with `UNIQUE` constraint. Retries hitting `COMPLETED` with matching `request_hash` immediately return the stored `response_status` and `response_body` without creating a second order or PaymentIntent. Retries while `IN_PROGRESS` return `409 IDEMPOTENCY_IN_PROGRESS`; differing `request_hash` returns `422 IDEMPOTENCY_KEY_CONFLICT`. |

---

## 5. Outbox Reliability & Stuck-Job Monitoring

All side-effect jobs (`SEND_EMAIL`, `SEND_PUSH`, `RELEASE_EXPIRED_HOLD`, `RECONCILE_STRIPE`) are persisted in `outbox_jobs` inside the originating business transaction.

| Reliability Control | Specification |
| :--- | :--- |
| **Duplicate Processing Prevention** | Workers claim batches using `SELECT ... FROM outbox_jobs WHERE status = 'PENDING' AND next_retry_at <= now() ORDER BY next_retry_at FOR UPDATE SKIP LOCKED LIMIT 20`, atomically transitioning rows to `PROCESSING` with `locked_by` and `lease_expires_at`. Domain event jobs also carry a unique `dedupe_key` (e.g., `order_confirmed:<order_id>:email`) preventing duplicate enqueueing. |
| **Job Execution Timeout & Lease** | Each external call (SES/FCM/Stripe) enforces a strict **30-second HTTP/SDK timeout**. Worker claims set `lease_expires_at = now() + interval '120 seconds'`. |
| **Exponential Backoff & Max Retries** | On transient error, `attempts` increments and `next_retry_at = now() + min(3600s, 15s * 2^(attempts - 1)) + jitter(0..5s)` (15s → 30s → 60s → 120s → 240s). Default **`max_attempts = 5`**. |
| **Dead-Letter Status** | When `attempts >= max_attempts` (or on permanent non-retryable errors such as malformed payload), status transitions to **`DEAD_LETTER`** with `dead_lettered_at = now()` and full `last_error` preserved for admin inspection/replay. |
| **Stuck-Job Recovery & Monitoring** | A periodic **lease reaper** (every 60s) resets `PROCESSING` jobs whose `lease_expires_at < now()` back to `PENDING` (incrementing `attempts`, or moving to `DEAD_LETTER` if `attempts >= max_attempts`). CloudWatch / health metrics alert when: `DEAD_LETTER` count > 0, oldest `PENDING` job age > 120s, or expired `PROCESSING` leases > 0. |

---

## 6. Financial Integrity & Irish Tax Compliance

1. **Decimal Precision & Currency Rounding**:
   - All EUR amounts use Python `Decimal` mapped to PostgreSQL `NUMERIC(12, 2)`; VAT rates use `NUMERIC(5, 4)`; quantities/weights use `NUMERIC(10, 3)`.
   - Rounding uses `ROUND_HALF_UP` to 2 decimal places (`Decimal("0.01")`) at explicit calculation boundaries. Conversion to integer cents happens strictly at the Stripe API boundary (`int((amount * Decimal("100")).quantize(Decimal("1")))`).
2. **Configurable VAT Calculations (No Hardcoded Tax Logic)**:
   - VAT rates are read from the database `tax_categories` table—**never** hardcoded in Python services.
   - Retail prices are VAT-inclusive (`unit_price_incl_vat`). Backwards VAT extraction calculates `net = (gross / (1 + rate)).quantize(Decimal("0.01"), ROUND_HALF_UP)` and `vat = gross - net` (supporting configurable line-level vs rate-bucket rounding pending Irish tax advisor confirmation in `OQ-03`).
3. **Discount Allocation Across Mixed-VAT Baskets**:
   - Discounts apply strictly to merchandise gross total (excluding DRS deposits and delivery fees).
   - Order-level promo discounts are allocated proportionally across merchandise `order_items` by line gross share using the **largest-remainder (penny allocation) method** so `SUM(order_items.discount_allocated) == order.discount_amount` to the exact cent, ensuring VAT reduction per tax category reconciles cleanly.
4. **Delivery Fee Tax Treatment**:
   - Controlled via configurable `store_settings.delivery_vat_mode` (`STANDARD_23`, `PROPORTIONAL`, `ZERO_OR_EXEMPT`) pending confirmation in `OQ-04`.
5. **Historical Price & VAT Snapshots**:
   - `order_items` persists immutable `unit_price_incl_vat`, `discount_allocated`, `tax_category_code_snapshot`, `vat_rate`, `vat_amount`, `deposit_amount`, and `line_total` at checkout time. Subsequent product price or VAT rate changes never mutate past orders or VAT reports.
6. **Refund Calculations**:
   - Refunds are calculated from snapshotted `order_items` net of `discount_allocated` (plus proportional delivery fee refund only on full pre-fulfilment order cancellation). DB enforces `amount_refunded <= amount_captured`.
7. **Payment Reconciliation**:
   - A scheduled daily reconciliation job (`RECONCILE_STRIPE`) compares Stripe settled `PaymentIntent` / `Refund` / `BalanceTransaction` records for the prior 24h against PostgreSQL `payments` and `refunds`, flagging any unmatched Stripe charges, manual dashboard refunds, or missing webhooks in `reconciliation_reports` / admin alerts.

---

## 7. Security, RBAC & GDPR Architecture

| Area | Control |
| :--- | :--- |
| **Customer Deletion & Anonymization (GDPR)** | `DELETE /api/v1/customers/me` checks for active non-terminal orders (`PENDING_PAYMENT` through `OUT_FOR_DELIVERY`/`READY_FOR_COLLECTION`). If active orders exist, deletion is rejected (`409 ACTIVE_ORDERS_EXIST`) until completed/cancelled. Otherwise, in one transaction: `users.email` becomes `deleted_<uuid>@anonymized.local`, `users.is_active = false`, `customer_profiles` PII (`first_name`, `last_name`, `phone`) is overwritten with `[REDACTED]`, `customer_addresses` are deleted, all `refresh_tokens` and `device_tokens` are revoked/deleted, and `anonymized_at` is stamped. |
| **Financial Record Retention** | Irish Revenue requires 6-year retention of VAT/sales records. `orders`, `order_items`, `payments`, and `refunds` use `ON DELETE RESTRICT` to `customer_profiles` so financial ledgers remain intact and auditable post-anonymization. Delivery recipient PII on `delivery_fulfilments` is masked post-dispute window per `OQ-17`. |
| **Refresh Token Revocation** | Opaque 256-bit refresh tokens stored as SHA-256 hashes with `family_id`. Single-use rotation revokes the prior token; presenting an already-revoked token immediately revokes the entire `family_id` (theft detection). Logout, password change, password reset, account deactivation, and GDPR deletion revoke **all** active refresh tokens for the user. |
| **Password Reset Security** | Reset endpoint always returns `202 Accepted` (prevents email enumeration), enforces IP/email rate limiting, issues a 256-bit cryptographically random token stored solely as a SHA-256 hash with **30-minute TTL** and single-use `used_at` enforcement, and revokes all active refresh tokens upon completion. |
| **Administrative Audit Trails** | `audit_logs` is append-only (application DB user granted `INSERT`/`SELECT` only on `audit_logs`; no `UPDATE`/`DELETE`). Every admin/staff mutation (price/VAT edit, stock adjustment, refund, promo change, slot override, role change, GDPR anonymization) logs `actor_user_id`, `actor_role`, `action`, `entity_type`, `entity_id`, `before_state`, `after_state`, `ip_address`, `request_id`, and `created_at` inside the mutating transaction. |
| **Access Control for Customer & Staff Info** | RBAC guards enforce least privilege: `CUSTOMER` accesses only own resources (`customer_id == current_customer.id`). `PICKER_STAFF` views only operational order fulfilment details (`GET /admin/orders`, delivery manifest, collection staging) and **cannot** browse/export customer lists, edit prices/VAT/settings, issue refunds, or view `audit_logs`. `STORE_MANAGER` manages catalogue, stock, slots, promos, refunds, and financial reports. Only `ADMIN` manages staff user roles, tax categories, store settings, and `audit_logs`. |
| **Transport & PCI Scope** | TLS 1.2/1.3 via AWS ACM + ALB, AWS WAF rate limiting, Argon2id password hashing, AWS Secrets Manager for secrets, and Stripe Elements / `flutter_stripe` PaymentSheet (PCI-DSS SAQ A). |

---

## 8. Proposed Repository Structure

```text
grocery-store/
├── .github/workflows/                # backend-ci.yml, web-ci.yml, mobile-ci.yml, deploy-aws.yml
├── backend/
│   ├── pyproject.toml                # Ruff, Mypy, Pytest, dependencies
│   ├── Dockerfile
│   ├── alembic.ini
│   ├── alembic/versions/
│   ├── app/
│   │   ├── main.py                   # FastAPI app, middleware, exception handlers
│   │   ├── config.py                 # Pydantic Settings
│   │   ├── worker.py                 # Outbox, lease reaper, expiry & reconciliation worker
│   │   ├── core/                     # database.py, uow.py, money.py, security.py, exceptions.py
│   │   ├── api/v1/                   # FastAPI routers + admin/ routers
│   │   └── modules/                  # 16 isolated domain modules
│   └── tests/                        # unit/, integration/, api/, security/
├── web/                              # Next.js App Router: (storefront) & (admin) + Playwright E2E
├── mobile/                           # Flutter iOS & Android app + widget/integration tests
├── scripts/generate-clients.sh       # OpenAPI -> TypeScript & Dart client generation
└── docker-compose.yml                # PostgreSQL 16, Backend, Worker, Mailpit
```

---

## 9. Deployment & Environments (`eu-west-1` Dublin)

- **Local**: `docker-compose.yml` (PostgreSQL 16, API, Worker, Mailpit) + Stripe CLI.
- **Staging**: Single ECS Fargate API + Worker task + RDS `db.t4g.micro` + Stripe Test Mode.
- **Production**: ALB (TLS 1.3) + WAF → 2x ECS Fargate API tasks + 1x Worker task → Amazon RDS PostgreSQL 16 (7–35 day PITR backups) + S3/CloudFront + SES (`eu-west-1`).
