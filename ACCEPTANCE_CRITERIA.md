# Acceptance Criteria & Quality Engineering Strategy

## 1. Test-Driven Development (TDD) Workflow

Every feature in Phase 1–4 follows this mandatory engineering loop:
1. **Define Acceptance Criteria** (Given / When / Then scenarios below).
2. **Write Failing Tests First** (Unit → DB Integration → API/Webhook → Security).
3. **Implement Minimum Compliant Code** (`API → Domain Service → Repository → DB`).
4. **Run Test Suite** (`pytest`).
5. **Run Static Analysis** (`ruff check`, `ruff format --check`, `mypy --strict app`).
6. **Review Edge Cases** (concurrency races, decimal penny rounding, idempotency, negative/zero bounds).

---

## 2. Quality & Verification Gates (CI Mandatory)

| Check | Tooling | Pass Criteria |
| :--- | :--- | :--- |
| **Lint & Formatting** | `ruff` | Zero errors or formatting diffs. |
| **Static Type Checking** | `mypy --strict` | Zero type errors; zero `float` usage in monetary/VAT modules. |
| **Unit Tests** | `pytest tests/unit` | 100% pass: configurable VAT math, largest-remainder discount split, order state machine, outbox backoff calculation. |
| **DB Integration Tests** | `pytest tests/integration` (PostgreSQL 16) | 100% pass: `SELECT ... FOR UPDATE`, expiry-vs-webhook race, outbox `SKIP LOCKED` & lease reaper, append-only `audit_logs` trigger. |
| **API & Webhook Tests** | `pytest tests/api` | 100% pass: idempotency (`IN_PROGRESS`/`COMPLETED`/conflict), signed Stripe webhooks, crash recovery. |
| **Security & GDPR Tests** | `pytest tests/security` | 100% pass: full RBAC matrix, refresh family revocation, password reset enumeration/TTL, GDPR anonymization + financial retention. |
| **End-to-End (E2E)** | Playwright (Web + Admin) & Flutter Integration Tests | Critical shopper & store operator journeys green before release. |

---

## 3. Feature & Resilience Acceptance Criteria

### AC-01: Authentication, Refresh Revocation, Password Reset & RBAC
- **Given** a registered customer, **When** they `POST /api/v1/auth/login`, **Then** they receive a 15-min JWT access token and a 30-day refresh token hashed with SHA-256 in `refresh_tokens`.
- **Given** an already-rotated refresh token, **When** replayed, **Then** the API returns `401` and revokes every token sharing that `family_id`.
- **Given** a password reset request for an unknown or valid email, **Then** `POST /api/v1/auth/password-reset/request` always returns `202 Accepted` (no email enumeration), creates a 30-min single-use SHA-256 hashed token for valid users, and upon confirmation revokes **all** active refresh tokens for that user.
- **Given** a `PICKER_STAFF` user, **When** they request `GET /api/v1/admin/reports/vat-summary`, `POST /api/v1/admin/orders/{id}/refunds`, `GET /api/v1/admin/audit-logs`, or bulk customer exports, **Then** the API returns `403 Forbidden`.

### AC-02: GDPR Anonymization & Audit Trail Integrity
- **Given** a customer with a `DELIVERED` order and no active non-terminal orders, **When** they call `DELETE /api/v1/customers/me`, **Then** `users.email` is anonymized, `customer_profiles` PII is scrubbed, `customer_addresses` are deleted, all tokens are revoked, and an `audit_logs` entry is written—while `orders`, `order_items`, `payments`, and `refunds` remain intact for 6-year Irish Revenue retention.
- **Given** a customer with an order in `CONFIRMED` or `OUT_FOR_DELIVERY`, **When** they call `DELETE /api/v1/customers/me`, **Then** the API returns `409 Conflict (ACTIVE_ORDERS_EXIST)`.
- **Given** an append-only `audit_logs` row, **When** any `UPDATE` or `DELETE` is attempted at the SQL level, **Then** PostgreSQL rejects the mutation.

### AC-03: Configurable Irish VAT, Penny Allocation & Historical Snapshots
- **Given** VAT rates configured dynamically in `tax_categories` (never hardcoded in Python) and a mixed-VAT basket with an order-level €5.00 promo discount and €0.30 DRS deposit:
  - **Then** the €5.00 discount excludes the DRS deposit and is apportioned across merchandise items using the largest-remainder method so `SUM(order_items.discount_allocated) == Decimal("5.00")` with zero penny drift.
  - **And** `order_items` snapshots `unit_price_incl_vat`, `discount_allocated`, `tax_category_code_snapshot`, `vat_rate`, `vat_amount`, and `deposit_amount`.
- **Given** an admin later updates a product price or tax category rate, **When** a past order receipt or VAT report is fetched, **Then** historical figures remain completely unchanged.

### AC-04: Inventory & Slot Concurrency (Six Mandatory Resilience Scenarios)
1. **Concurrent Checkout for Last Stock**:
   - **Given** `on_hand_qty = 1, reserved_qty = 0`, **When** 10 concurrent `POST /api/v1/checkout/confirm` requests run (`asyncio.gather`) for 1 unit each, **Then** exactly 1 succeeds (`201`), 9 return `409 (INSUFFICIENT_STOCK)`, `reserved_qty == 1`, and 0 deadlocks occur (verified across multi-item reversed-order baskets via `ORDER BY product_id ASC`).
2. **Concurrent Booking for Last Delivery Slot**:
   - **Given** a slot with `max_orders = 10, reserved_count = 9`, **When** 5 concurrent checkouts target that slot, **Then** exactly 1 succeeds and 4 return `409 (SLOT_FULL)` with `reserved_count == 10`.
3. **Reservation Expiry During Payment Processing**:
   - **Given** a `PENDING_PAYMENT` order whose 15-min `stock_reservations` expires and is reclaimed by the worker (`order.status = CANCELLED`, `reserved_qty` & `reserved_count` decremented):
   - **When** a late Stripe `payment_intent.succeeded` webhook subsequently arrives for that order, **Then** the handler does **not** confirm the order or oversell inventory; it initiates a full automatic Stripe refund (`EXPIRY_RACE_AUTO_REFUND`), logs a critical reconciliation/audit record, and notifies the customer.
4. **Duplicate Payment Webhook Delivery**:
   - **Given** a valid signed `payment_intent.succeeded` webhook delivered 3 times concurrently or sequentially, **Then** `webhook_events.stripe_event_id` ensures exactly 1 transition to `CONFIRMED`, 1 stock commit, and 1 set of outbox notification jobs; subsequent deliveries return `200 OK` as no-ops.
5. **Application Failure After Successful Payment / Stripe Call**:
   - **Given** Tx1 commits `Order` (`PENDING_PAYMENT`) and Stripe `PaymentIntent.create` succeeds with `idempotency_key=f"pi_create_{order_id}"`, **When** the API crashes before Tx2 persists `payments` (or the client disconnects after completing 3DS2 payment), **Then**:
     - Retrying checkout with the same `Idempotency-Key` recovers cleanly via Stripe's deterministic key without creating a second PaymentIntent; AND
     - Receiving `payment_intent.succeeded` with `metadata.order_id` upserts the missing `payments` record and confirms the order cleanly.
6. **Checkout Retries Using Same `Idempotency-Key`**:
   - **Given** `Idempotency-Key: k1`:
     - Sequential retry after completion returns cached `201` with zero duplicate orders/reservations/PaymentIntents.
     - Simultaneous in-flight request while `status == 'IN_PROGRESS'` returns `409 (IDEMPOTENCY_IN_PROGRESS)`.
     - Reuse of `k1` with modified cart/slot payload returns `422 (IDEMPOTENCY_KEY_CONFLICT)`.

### AC-05: Outbox Reliability & Stuck-Job Recovery
- **Given** a transient failure from SES or FCM during job execution (exceeding 30s timeout or returning 5xx):
  - **Then** the worker releases the job back to `PENDING` with `next_retry_at` following exponential backoff (`15s * 2^(attempts - 1)` + jitter), up to `max_attempts = 5`.
  - **And** on the 5th failure, status becomes `DEAD_LETTER` with `dead_lettered_at` and `last_error` populated.
- **Given** a worker process crashes mid-job leaving `status = 'PROCESSING'` past `lease_expires_at`:
  - **When** the lease reaper runs, **Then** the stuck job is reclaimed to `PENDING` (or `DEAD_LETTER` if `attempts >= max_attempts`).
- **Given** 2 concurrent worker processes polling `outbox_jobs`, **Then** `FOR UPDATE SKIP LOCKED` ensures each job is executed by at most 1 worker.

### AC-06: Refunds, Substitutions & Daily Payment Reconciliation
- **Given** a `CONFIRMED` order cancelled by customer before `slot.cutoff_at`, **Then** a full refund is issued and stock/slot capacity are released.
- **Given** an item marked `OUT_OF_STOCK` or substituted with a cheaper product (€3.50 → €2.80), **Then** the partial refund equals the snapshotted net item price minus allocated discount (`€0.70` delta on substitution), and `SUM(refunds.amount) <= payment.amount_captured` is enforced.
- **Given** daily `RECONCILE_STRIPE` job execution comparing Stripe settled charges/refunds against PostgreSQL `payments`/`refunds`, **When** totals match, **Then** `reconciliation_runs.status = 'MATCHED'`; **When** a discrepancy exists (e.g., manual Stripe dashboard refund), **Then** `status = 'MISMATCH_FOUND'` and an admin alert is raised.

### AC-07: End-to-End Customer & Admin Journeys
- **Customer Web & Mobile**: Register → Search/Browse → Add to Cart → Apply Promo → Select Eircode-validated Delivery or Collection Slot → Pay via Stripe Test Card (3DS2) → Receive Email & FCM Push → Track Order.
- **Admin Portal**: Pick items → Record Substitution → Mark `PACKED` → Dispatch Delivery / Ready Collection → Complete Handover → Export Irish VAT Summary CSV reconciling to cent-level.
