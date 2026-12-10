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

## 4. Inventory Concurrency, Global Lock Order & Payment Recovery

### 4.1 Global Database Lock Ordering

To eliminate deadlocks across all concurrent transactional workflows, every service that locks multiple concurrency-sensitive tables **must** acquire `SELECT ... FOR UPDATE` row locks in this exact global order:

1. **`orders`** (target order row)
2. **`fulfilment_slots`** (slot row)
3. **`inventory_items`** (ordered strictly by `product_id ASC`)
4. **`stock_reservations`** (ordered strictly by `product_id ASC`)

All workflows adhere to this invariant:
- **Checkout (`Tx1`)**: Inserts the `PENDING_PAYMENT` row into `orders` first (establishing and owning the order row within `Tx1` before acquiring remaining locks), then locks `fulfilment_slots` `FOR UPDATE`, then locks `inventory_items` `FOR UPDATE ORDER BY product_id ASC`, then inserts `stock_reservations` (`ACTIVE`). If slot capacity, cutoff, or stock validation fails, `Tx1` rolls back cleanly with zero side effects.
- **Payment Confirmation (Webhook / Recovery)**: Locks `orders` `FOR UPDATE` → `fulfilment_slots` (read/verify) → `inventory_items` `FOR UPDATE ORDER BY product_id ASC` → `stock_reservations` `FOR UPDATE ORDER BY product_id ASC`.
- **Reservation Expiry / Stale Payment Recovery**: Locks `orders` `FOR UPDATE SKIP LOCKED` → `fulfilment_slots` `FOR UPDATE` → `inventory_items` `FOR UPDATE ORDER BY product_id ASC` → `stock_reservations` `FOR UPDATE ORDER BY product_id ASC`.
- **Order Cancellation (Customer / Admin)**: Locks `orders` `FOR UPDATE` → `fulfilment_slots` `FOR UPDATE` → `inventory_items` `FOR UPDATE ORDER BY product_id ASC` → `stock_reservations` `FOR UPDATE ORDER BY product_id ASC`.
- **Picking & Post-Pick Partial Refund**: Locks `orders` `FOR UPDATE` → (if returning unpicked/substituted stock) `inventory_items` `FOR UPDATE ORDER BY product_id ASC` → `payments` `FOR UPDATE` before inserting `refunds`.

### 4.2 Atomic Checkout & Payment Failure Recovery Flow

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

    Note over Svc,DB: Phase A — Idempotency Gate, Pending Order & Holds (Tx1)
    Svc->>DB: BEGIN Tx1
    Svc->>DB: INSERT idempotency_keys (status='IN_PROGRESS') ON CONFLICT DO NOTHING
    alt Key already COMPLETED with same hash
        DB-->>Svc: Return cached status + response_body (no side effects)
    else Key IN_PROGRESS concurrently
        Svc-->>App: 409 IDEMPOTENCY_IN_PROGRESS
    else Key reused with different payload hash
        Svc-->>App: 422 IDEMPOTENCY_KEY_CONFLICT
    end
    Svc->>DB: Verify store_settings.tax_config_confirmed = TRUE
    Svc->>DB: Insert Order (status='PENDING_PAYMENT')
    Svc->>DB: Lock fulfilment_slot FOR UPDATE (verify capacity & cutoff)
    Svc->>DB: Lock inventory_items FOR UPDATE ORDER BY product_id ASC
    Svc->>DB: Verify available_qty >= requested_qty (else ROLLBACK Tx1)
    Svc->>DB: Insert StockReservations (ACTIVE, expires_at = now + 15m)
    Svc->>DB: Increment slot.reserved_count & inventory.reserved_qty
    Svc->>DB: COMMIT Tx1

    Note over Svc,Stripe: Phase B — External PaymentIntent (Deterministic Stripe Key)
    Svc->>Stripe: PaymentIntent.create(amount_cents, eur, idempotency_key="pi_create_"+order_id, metadata={order_id})
    alt Definitive Stripe Rejection (e.g. 4xx InvalidRequest / CardError)
        Svc->>DB: BEGIN Tx_Compensate (Locks: Order -> Slot -> Inventory ASC -> Reservations)
        Svc->>DB: Set Order=CANCELLED, Reservations=RELEASED, decrement slot & inventory, log history
        Svc->>DB: Update idempotency_keys (COMPLETED, 402/422 error response) & COMMIT
        Svc-->>App: 402 / 422 PAYMENT_REJECTED
    else Network Timeout / 5xx / Unknown Stripe Status
        Note over Svc,DB: NEVER release stock or slot holds while Stripe status is uncertain!
        Svc->>DB: Keep Order=PENDING_PAYMENT & Reservations=ACTIVE
        Svc-->>App: 503 PAYMENT_STATUS_UNCERTAIN (safe to retry with same Idempotency-Key)
    end

    Note over Svc,DB: Phase C — Persist Payment & Complete Idempotency (Tx2)
    Svc->>DB: BEGIN Tx2: Lock Order FOR UPDATE; upsert Payment(REQUIRES_PAYMENT), update idempotency_keys(COMPLETED, 201, body)
    Svc->>DB: COMMIT Tx2
    Svc-->>App: 201 Created {order_id, client_secret}
```

> [!IMPORTANT]
> **Why `Tx1` Cannot Be Rolled Back After Commit**: Once `Tx1` commits the `PENDING_PAYMENT` order and holds, a subsequent failure in Phase B **cannot** roll back `Tx1`. Definitive Stripe rejections execute an explicit **compensating transaction (`Tx_Compensate`)** following the global lock order. Uncertain failures (timeouts, 5xx, connection drops) **never** release reservations—they leave `Order = PENDING_PAYMENT` intact for deterministic idempotency retry or scheduled reconciliation recovery.

### 4.3 Handling the Six Critical Concurrency & Failure Scenarios

| Scenario | Deterministic System Behavior |
| :--- | :--- |
| **1. Concurrent checkout for last available stock** | `Tx1` creates the `PENDING_PAYMENT` order, locks `fulfilment_slots`, then locks `inventory_items` strictly `ORDER BY product_id ASC` using `SELECT ... FOR UPDATE`. The first transaction reserves the unit (`reserved_qty` incremented) and commits; contenders see `on_hand_qty - reserved_qty < requested`, roll back `Tx1`, and return `409 INSUFFICIENT_STOCK`. DB `CHECK (reserved_qty <= on_hand_qty)` enforces the invariant. |
| **2. Concurrent booking for last delivery slot** | `Tx1` locks the target `fulfilment_slots` row `FOR UPDATE` after inserting the pending order. Only one transaction increments `reserved_count` up to `max_orders`; concurrent contenders roll back `Tx1` and fail with `409 SLOT_FULL`, backed by `CHECK (reserved_count <= max_orders)`. |
| **3. Reservation expiry during payment processing** | When a reservation passes `expires_at` (`now() > expires_at`), the scheduled recovery worker locks `orders` `FOR UPDATE SKIP LOCKED`, checks Stripe PaymentIntent status via `PaymentIntent.retrieve` (or deterministic `pi_create_{order_id}`): if not succeeded, attempts `stripe.PaymentIntent.cancel`. **Only after Stripe confirms cancellation (or no PaymentIntent exists)** does it lock `Slot → Inventory ASC → Reservations` to mark `EXPIRED`, decrement counts, and set `Order = CANCELLED`. If Stripe reports `succeeded` (or a late `payment_intent.succeeded` webhook arrives after the order was already marked `CANCELLED`), the handler **never** resurrects an unreserved order; it executes an idempotent full Stripe refund (`EXPIRY_RACE_AUTO_REFUND`), logs an audit/alert record, and notifies the customer. |
| **4. Duplicate payment webhook delivery** | `POST /api/v1/webhooks/stripe` verifies `Stripe-Signature` on raw bytes, inserts `(stripe_event_id, event_type, payload_hash, status='RECEIVED')` via `ON CONFLICT (stripe_event_id) DO NOTHING`, and locks the `webhook_events` row `FOR UPDATE`. If `status == 'PROCESSED'` (already committed), it returns `200 OK` as a no-op. `status = 'PROCESSED'` and `processed_at = now()` are written **only at the end of the transaction** right before committing the order/payment update. |
| **5. Application failure after successful payment** | **Client disconnect after 3DS2**: Stripe's `payment_intent.succeeded` webhook confirms the order asynchronously.<br>**API crash after `PaymentIntent.create` before `Tx2` commits**: Because `Order` (`PENDING_PAYMENT`) committed in `Tx1` and Stripe used deterministic `idempotency_key=f"pi_create_{order_id}"` + `metadata={"order_id": str(order_id)}`: (a) retrying checkout with the same `Idempotency-Key` (or the scheduled recovery job) retrieves/creates with `pi_create_{order_id}` to obtain the exact same PaymentIntent and completes `Tx2`, and (b) an incoming `payment_intent.succeeded` webhook resolves `order_id` from `metadata`, upserts `payments`, transitions `stock_reservations` to `COMMITTED`, and confirms the order. |
| **6. Checkout retries using same `Idempotency-Key`** | `Tx1` inserts `(user_id, endpoint, key, request_hash, status='IN_PROGRESS')` with `UNIQUE` constraint. Retries hitting `COMPLETED` with matching `request_hash` return the cached `response_status` and `response_body`. Retries while `IN_PROGRESS` (or while recovering an uncertain Phase B state) return `409 IDEMPOTENCY_IN_PROGRESS` (or recover `pi_create_{order_id}` if stale); differing `request_hash` returns `422 IDEMPOTENCY_KEY_CONFLICT`. |

### 4.4 Scheduled Stale `PENDING_PAYMENT` Recovery Process

A periodic background job (`RECOVER_STALE_PAYMENTS`, running every 60 seconds in `app/worker.py`) handles orders stuck in `PENDING_PAYMENT` due to Phase B crashes, network timeouts, or abandoned checkouts:
1. Queries `orders` where `status = 'PENDING_PAYMENT'` and `created_at < now() - interval '2 minutes'` (or `stock_reservations.expires_at < now()`), locking each candidate row via `SELECT ... FROM orders WHERE ... FOR UPDATE SKIP LOCKED`.
2. **Idempotent Stripe Check**: If a `payments` row exists, calls `PaymentIntent.retrieve(stripe_payment_intent_id)`; if missing, calls `PaymentIntent.create(..., idempotency_key=f"pi_create_{order_id}")` with the exact original amount/metadata to check/recover any PaymentIntent created before a crash.
3. **Branch on Authoritative Stripe Status**:
   - **`succeeded`**: If the order still holds `ACTIVE` reservations, transitions `Order -> CONFIRMED`, `Payment -> SUCCEEDED`, `StockReservation -> COMMITTED`, and updates `idempotency_keys` to `COMPLETED` (identical idempotent path as webhook—cannot double-confirm).
   - **`processing` / `requires_capture` / Stripe API timeout or 5xx**: **Leaves reservations intact** until Stripe reaches a terminal state (never releases stock/slot prematurely while payment status is uncertain).
   - **`requires_payment_method` / `requires_confirmation` / `requires_action` / `canceled`**: If `expires_at > now()`, leaves active for the shopper; once `expires_at <= now()`, cancels the PaymentIntent on Stripe (if not already canceled) and, only upon confirmed cancellation, follows global lock order (`Order → Slot → Inventory ASC → Reservations`) to mark `Order = CANCELLED`, `StockReservation = EXPIRED`, decrement counts, and log `OrderStatusHistory`. If `PaymentIntent.cancel` fails because the customer paid in the exact same millisecond (`succeeded`), transitions to the `succeeded` branch (confirm if reservations still active, or `EXPIRY_RACE_AUTO_REFUND` if already expired).

---

## 5. Outbox Reliability & Stuck-Job Monitoring

All side-effect jobs (`SEND_EMAIL`, `SEND_PUSH`, `RECOVER_STALE_PAYMENTS`, `RECONCILE_STRIPE`) are persisted in `outbox_jobs` inside the originating business transaction (with `RECOVER_STALE_PAYMENTS` and `RECONCILE_STRIPE` also scheduled periodically by `app/worker.py`).

Workers claim batches of pending jobs using this exact PostgreSQL query before transitioning claimed rows to `PROCESSING` with `locked_by` and `lease_expires_at`:

```sql
SELECT *
FROM outbox_jobs
WHERE status = 'PENDING'
  AND next_retry_at <= now()
ORDER BY next_retry_at
LIMIT 20
FOR UPDATE SKIP LOCKED;
```

| Reliability Control | Specification |
| :--- | :--- |
| **Duplicate Processing Prevention** | `FOR UPDATE SKIP LOCKED` prevents concurrent workers from claiming the same row while transitioning `PENDING -> PROCESSING`. Domain event jobs also carry a unique `dedupe_key` (e.g., `order_confirmed:<order_id>:email`) preventing duplicate enqueueing. |
| **Job Execution Timeout & Lease** | Each external call (SES/FCM/Stripe) enforces a strict **30-second HTTP/SDK timeout**. Worker claims set `lease_expires_at = now() + interval '120 seconds'`. |
| **Exponential Backoff & Max Retries** | On transient error, `attempts` increments and `next_retry_at = now() + min(3600s, 15s * 2^(attempts - 1)) + jitter(0..5s)` (15s → 30s → 60s → 120s → 240s). Default **`max_attempts = 5`**. |
| **Dead-Letter Status** | When `attempts >= max_attempts` (or on permanent non-retryable errors such as malformed payload), status transitions to **`DEAD_LETTER`** with `dead_lettered_at = now()` and full `last_error` preserved for admin inspection/replay (synchronized back to the linked `notifications` row when applicable). |
| **Stuck-Job Recovery & Monitoring** | A periodic **lease reaper** (every 60s) resets `PROCESSING` jobs whose `lease_expires_at < now()` back to `PENDING` (incrementing `attempts`, or moving to `DEAD_LETTER` if `attempts >= max_attempts`). CloudWatch / health metrics alert when: `DEAD_LETTER` count > 0, oldest `PENDING` job age > 120s, or expired `PROCESSING` leases > 0. |

### 5.1 Customer Notification Delivery Pipeline (3-Phase Transaction-Safe Dispatch)

1. **Outbox Event Emission**: Domain state transitions (`ORDER_CONFIRMED`, `PAYMENT_ACTION_REQUIRED`, picking/packing/dispatch/delivery/collection, `EXPIRY_RACE_AUTO_REFUND`, `REFUND_REQUEST_UNDER_REVIEW`/`APPROVED`/`CANCELLED`, `RETURN_REJECTED`/`RECEIVED`/`CANCELLED`, and opt-in marketing events `PROMOTIONAL_OFFER`/`LOYALTY_ANNOUNCEMENT`/`SPECIAL_CAMPAIGN`) enqueue deduplicated rows in `outbox_jobs` inside the domain transaction.
2. **3-Phase At-Least-Once Execution (`OutboxProcessorService._execute_email_job`)**:
   - **Phase 1 — Dispatch Authorization Cutoff (Short DB TX)**: Acquire/lock `customer_profiles` → `customer_notification_preferences` and `notifications` (`uq_notifications_idempotency_key` + `FOR UPDATE`), short-circuit already `SENT`/`SKIPPED` rows, evaluate category consent rules (`SKIPPED` with `MARKETING_CONSENT_REQUIRED` if consent is absent/withdrawn before cutoff), render responsive XSS-escaped store HTML/text templates distinguishing `TRANSACTIONAL` vs `MARKETING`, and commit Tx1 **before releasing DB locks and calling SES**. Database locks are never held across external network I/O; withdrawals committed after Tx1 cutoff block all subsequent queued/retried jobs while an already-authorized in-flight SES call completes.
   - **Phase 2 (External I/O, No Open DB TX)**: Dispatch via `EmailDispatcher` (`LoggingEmailDispatcher` in local/CI/test environments; `SesEmailDispatcher` in AWS `eu-west-1` production).
   - **Phase 3 (Short DB TX — Tx2)**: Append an immutable `notification_delivery_attempts` record (`DeliveryAttemptStatus`, redacting any email strings from error details) and update `notifications` / `outbox_jobs` status (or schedule exponential backoff / dead-letter on failure).
   - **Delivery Semantics**: External email delivery is **at-least-once** across the Phase 2/Phase 3 boundary (SES HTTP acceptance and PostgreSQL Tx2 cannot participate in one atomic transaction, so a DB write failure or crash between SES acceptance and Tx2 commit triggers lease recovery/retry and can send a duplicate email; once Tx2 commits `SENT`, subsequent replays/duplicate workers are idempotently suppressed).

---

## 6. Financial Integrity & Irish Tax Compliance

1. **Decimal Precision & Currency Rounding**:
   - All EUR amounts use Python `Decimal` mapped to PostgreSQL `NUMERIC(12, 2)`; VAT rates use `NUMERIC(5, 4)`; quantities/weights use `NUMERIC(10, 3)`.
   - Rounding uses `ROUND_HALF_UP` to 2 decimal places (`Decimal("0.01")`) at explicit calculation boundaries. Conversion to integer cents happens strictly at the Stripe API boundary (`int((amount * Decimal("100")).quantize(Decimal("1")))`).
2. **Configurable VAT Calculations & Explicit Production Guard (No Hardcoded Tax Logic)**:
   - VAT rates are read from the database `tax_categories` table—**never** hardcoded in Python services.
   - Retail prices are VAT-inclusive (`unit_price_incl_vat`). Backwards VAT extraction calculates `net = (gross / (1 + rate)).quantize(Decimal("0.01"), ROUND_HALF_UP)` and `vat = gross - net` (supporting configurable `vat_rounding_mode`: `LINE_LEVEL` vs `BUCKET_LEVEL`, confirmed in `OQ-03`).
   - **Tax Confirmation Guard**: `store_settings.delivery_vat_mode` defaults to `NULL` and `store_settings.tax_config_confirmed` defaults to `FALSE`. Checkout **blocks** (`422 TAX_CONFIGURATION_UNCONFIRMED`) until an administrator explicitly records accountant-approved `tax_categories`, `vat_rounding_mode`, and `delivery_vat_mode`—preventing unapproved defaults from silently becoming production tax behavior.
3. **Irish DRS Deposit Semantics**:
   - `products.deposit_amount_eur` represents the **per-unit** DRS deposit (`0.00` if exempt).
   - `order_items.deposit_amount` stores the **extended line deposit** (`deposit_amount_eur * ordered_qty`), which is 0%-VAT and excluded from promotional discounts.
4. **Discount Allocation Across Mixed-VAT Baskets**:
   - Discounts apply strictly to merchandise gross total (excluding DRS deposits and delivery fees).
   - Order-level promo discounts are allocated proportionally across merchandise `order_items` by line gross share using the **largest-remainder (penny allocation) method** so `SUM(order_items.discount_allocated) == order.discount_amount` to the exact cent, ensuring VAT reduction per tax category reconciles cleanly.
5. **Delivery Fee Tax Treatment**:
   - Controlled via configurable `store_settings.delivery_vat_mode` (`STANDARD_23`, `PROPORTIONAL`, `ZERO_OR_EXEMPT`), which remains `NULL` until confirmed in `OQ-04`.
6. **Historical Price & VAT Snapshots**:
   - `order_items` persists immutable `unit_price_incl_vat`, `discount_allocated`, `tax_category_code_snapshot`, `vat_rate`, `vat_amount`, `deposit_amount`, and `line_total` at checkout time. Subsequent product price or VAT rate changes never mutate past orders or VAT reports.
7. **Concurrent Refund Safety & Calculations**:
   - Refunds are calculated from snapshotted `order_items` net of `discount_allocated` (plus delivery fee refund only on full pre-fulfilment order cancellation).
   - All refund operations lock the `payments` row with `SELECT ... FOR UPDATE`, verify `SUM(refunds.amount WHERE status IN ('PENDING', 'SUCCEEDED')) + new_refund <= payment.amount_captured`, and atomically update `payments.amount_refunded` alongside DB `CHECK (amount_refunded <= amount_captured)`.
8. **Payment Reconciliation**:
   - A scheduled daily reconciliation job (`RECONCILE_STRIPE`) compares Stripe settled `PaymentIntent` / `Refund` / `BalanceTransaction` records for the prior 24h against PostgreSQL `payments` and `refunds`, persisting results and mismatches in **`reconciliation_runs`** and raising admin alerts on discrepancy.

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
| **Marketing Consent & ePrivacy Compliance** | Explicit opt-in required for marketing emails (`marketing_email_consent = false` by default); all consent grants/withdrawals write append-only `marketing_consent_history` rows and `MARKETING_CONSENT_UPDATED` audit logs. Transactional operational notices cannot be disabled by marketing opt-out and must not carry promotional content. *Legal confirmation required before production*: final copy/retention review with Irish legal counsel under GDPR Articles 6/7, EU ePrivacy Directive, and Irish SI 336/2011 (strictly disallowing unconsented marketing or relying on soft opt-in without verified legal sign-off). |
| **External Catalogue Enrichment & Licensing (`3G.11` / `3G.12.1`)** | Open Food Facts (`ODbL-1.0`) structured metadata is staged via `catalogue_enrichments` and applied field-by-field only after `STORE_MANAGER`+ approval with optimistic concurrency. Failed retries claim atomic ownership (`RETRYING` + `retry_claimed_at` lease) before external HTTP calls so concurrent retries return `409 Conflict` without duplicating lookups. Multi-instance quotas share `PostgresSlidingWindowRateLimiter`. Raw snapshots expire via `OutboxWorker` maintenance (`CATALOGUE_ENRICHMENT_SNAPSHOT_RETENTION_DAYS`). Product photos carry contributor/packaging rights separate from ODbL (`CATALOGUE_ENRICHMENT_ALLOW_EXTERNAL_IMAGES=false` by default; SSRF-hardened DNS-IP-pinned pre-Tx2 downloads with SNI verification and no redirects + storage compensation on Tx2 failure). Persistent object storage (`MEDIA_STORAGE_BACKEND=s3`, `S3MediaStorageProvider`) is mandatory in `staging` and `production`; `LocalMediaStorageProvider` is strictly for local dev/test and fails startup in deployed environments. `OutboxWorker` coordinates cross-replica orphan/missing-object recovery via a PostgreSQL session advisory lock without holding DB transactions open across S3 calls. |
| **Production Configuration Safeguards (`3G.12.1` / `3G.12.3`)** | API (`create_app` lifespan) and worker (`run_worker_main`) fail fast at startup if `APP_ENV=staging|production` attempts to use `local` media storage, misses S3 credentials/bucket/lifecycle cleanup capability, lacks `DB_SSL_REQUIRED=true` in production (without explicit override), uses `*` wildcards or non-HTTPS origins in `CORS_ALLOWED_ORIGINS`/`TRUSTED_HOSTS`, uses `sk_test_`/`rk_test_`/`pk_test_` Stripe test keys or non-`whsec_` secrets in production, or supplies invalid `TRUSTED_PROXY_IPS` CIDRs. Containers drop root (`appuser`/`node`), staging Compose runs `scripts.migrate_with_lock` once before traffic, and `scripts.db_backup_restore` + `scripts.verify_deployment` validate PITR backups, S3 lifecycle, Stripe, SES, and HTTP smoke gates. See [DEPLOYMENT_AND_MEDIA_OPERATIONS.md](./DEPLOYMENT_AND_MEDIA_OPERATIONS.md), [PRODUCTION_READINESS_RUNBOOK.md](./PRODUCTION_READINESS_RUNBOOK.md), [env.staging.example](./env.staging.example), and [env.production.example](./env.production.example). |
| **Reliability & Observability (`3G.12.2`)** | End-to-end validated `X-Correlation-ID` / `X-Request-ID` propagation across Next.js BFF (`web/src/lib/observability.ts`), FastAPI HTTP middleware/exception handlers (`app/main.py`, `app/api/error_handlers.py`), outbox payloads, and worker dispatch execution (`bind_correlation_context`). Structured JSON logs recursively scrub DSN passwords, Bearer/Basic tokens, cookies, credentials, and emails across nested dicts, lists, and tuples. `OutboxWorker` enforces single-loop-per-process guards, an independent serialized periodic PostgreSQL heartbeat task (`worker_heartbeats`, migration `0015`) that updates `last_heartbeat_at` without advancing `last_progress_at`, and strict `SIGINT`/`SIGTERM` drain bounded by `WORKER_SHUTDOWN_GRACE_SECONDS` (cancelling incomplete work on deadline expiry, persisting `ERROR` instead of `STOPPED`, and leaving `PROCESSING` leases recoverable via `OUTBOX_LEASE_TTL_SECONDS` reaping), enabling multi-instance staleness/progress/failure detection via `/health/workers`, `/api/v1/admin/ops/*`, and token-protected Prometheus `/metrics` (`METRICS_AUTH_TOKEN` mandatory in staging/production). |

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
