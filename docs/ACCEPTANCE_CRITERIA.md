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

### AC-03: Configurable Irish VAT, Tax Guard, DRS Semantics & Penny Allocation
- **Given** `store_settings.tax_config_confirmed == FALSE` or `delivery_vat_mode IS NULL`, **When** a customer calls `POST /api/v1/checkout/preview` or `POST /api/v1/checkout/confirm`, **Then** the API blocks checkout with `422 (TAX_CONFIGURATION_UNCONFIRMED)` until accountant-approved settings are confirmed.
- **Given** VAT rates configured dynamically in `tax_categories` (never hardcoded in Python) and a mixed-VAT basket containing 2 units of a product with per-unit `deposit_amount_eur = 0.15` and an order-level €5.00 promo discount:
  - **Then** `order_items.deposit_amount` equals `0.30` (extended line deposit = `0.15 * 2`, 0% VAT), excluded from promotional discounts.
  - **And** the €5.00 discount is apportioned across merchandise items using the largest-remainder method so `SUM(order_items.discount_allocated) == Decimal("5.00")` with zero penny drift.
  - **And** `order_items` snapshots `unit_price_incl_vat`, `discount_allocated`, `tax_category_code_snapshot`, `vat_rate`, `vat_amount`, and `deposit_amount`.
- **Given** an admin later updates a product price or tax category rate, **When** a past order receipt or VAT report is fetched, **Then** historical figures remain completely unchanged.

### AC-04: Inventory, Global Lock Order & Payment Recovery Scenarios
1. **Concurrent Checkout of Last Available Stock**:
   - **Given** `on_hand_qty = 1, reserved_qty = 0`, **When** 10 concurrent `POST /api/v1/checkout/confirm` requests run (`asyncio.gather`) for 1 unit each, **Then** exactly 1 succeeds (`201`), 9 roll back `Tx1` and return `409 (INSUFFICIENT_STOCK)`, and `reserved_qty == 1`.
2. **Reversed Multi-Product Basket Lock Acquisition**:
   - **Given** two concurrent checkouts ordering `[Product A, Product B]` and `[Product B, Product A]` respectively, **When** executed simultaneously, **Then** both acquire locks in global order (`Order → Slot → Inventory ORDER BY product_id ASC → Reservations`) with **zero PostgreSQL deadlocks**.
3. **Concurrent Booking for Last Delivery Slot**:
   - **Given** a slot with `max_orders = 10, reserved_count = 9`, **When** 5 concurrent checkouts target that slot, **Then** exactly 1 succeeds and 4 roll back `Tx1` and return `409 (SLOT_FULL)` with `reserved_count == 10`.
4. **Checkout vs. Reservation-Expiry Race**:
   - **Given** an expired `PENDING_PAYMENT` reservation being swept by `RECOVER_STALE_PAYMENTS` concurrently with a new checkout for the freed unit, **When** both run in parallel, **Then** global lock order (`Order → Slot → Inventory ASC → Reservations`) serializes updates without deadlocks, `reserved_qty` stays within `[0, on_hand_qty]`, and no unit is lost or double-allocated.
5. **Payment Webhook vs. Expiry Race**:
   - **Given** a `PENDING_PAYMENT` order whose 15-min `stock_reservations` expired and was cancelled (`order.status = CANCELLED`, `reserved_qty` & `reserved_count` decremented):
   - **When** a late Stripe `payment_intent.succeeded` webhook subsequently arrives for that order, **Then** the handler does **not** confirm the order or oversell inventory; it initiates an idempotent automatic Stripe refund (`EXPIRY_RACE_AUTO_REFUND`), logs an audit/alert record, and notifies the customer.
6. **Concurrent Cancellation and Inventory Release**:
   - **Given** a `CONFIRMED` order cancelled concurrently by customer/admin (or two simultaneous cancel requests), **When** processed under global lock order (`Order → Slot → Inventory ASC → Reservations`), **Then** `reserved_qty` and `slot.reserved_count` are released **at most once**, the second request receives `409 (ORDER_ALREADY_CANCELLED)`, and only 1 Stripe refund is created.
7. **Stripe Rejection vs. Uncertain Network Timeout & Stale Payment Recovery**:
   - **Given** `Tx1` has committed `Order` (`PENDING_PAYMENT`) + `ACTIVE` holds:
     - **When** Stripe returns a definitive rejection (`4xx` CardError / InvalidRequest), **Then** `Tx_Compensate` runs under global lock order to set `Order = CANCELLED`, `StockReservation = RELEASED`, and decrement `slot`/`inventory` holds.
     - **When** Stripe times out or returns `5xx` (uncertain status), **Then** reservations are **never released** (`503 PAYMENT_STATUS_UNCERTAIN`), and retrying with `Idempotency-Key` or running `RECOVER_STALE_PAYMENTS` checks Stripe with `pi_create_{order_id}`—confirming idempotently if `succeeded`, preserving holds if still pending before `expires_at`, and cancelling on Stripe before releasing holds after `expires_at`.
8. **Duplicate Payment Webhook Delivery & Post-Commit `processed_at`**:
   - **Given** a valid signed `payment_intent.succeeded` webhook:
     - If the business transaction rolls back mid-flight, `webhook_events.processed_at` remains `NULL` (`status != 'PROCESSED'`) so Stripe retry reprocesses it.
     - Once committed (`status = 'PROCESSED'`, `processed_at` set), 3 subsequent duplicate deliveries return `200 OK` as no-ops with zero duplicate stock commits or notifications.
9. **Application Failure After Successful Payment / PaymentIntent Creation**:
   - **Given** `Tx1` commits `Order` (`PENDING_PAYMENT`) and Stripe `PaymentIntent.create` succeeds with `idempotency_key=f"pi_create_{order_id}"`, **When** the API crashes before `Tx2` persists `payments` (or client disconnects after 3DS2 payment), **Then** both `Idempotency-Key` retry / `RECOVER_STALE_PAYMENTS` (via `pi_create_{order_id}`) and `payment_intent.succeeded` (via `metadata.order_id`) recover `payments` and confirm the order idempotently.
10. **Checkout Retries Using Same `Idempotency-Key`**:
    - **Given** `Idempotency-Key: k1`, completed retry returns cached `201`, concurrent `IN_PROGRESS` returns `409 (IDEMPOTENCY_IN_PROGRESS)`, and differing payload hash returns `422 (IDEMPOTENCY_KEY_CONFLICT)`.

### AC-05: Outbox Reliability & Stuck-Job Recovery
- **Given** a transient failure from SES or FCM during job execution (exceeding 30s timeout or returning 5xx):
  - **Then** the worker releases the job back to `PENDING` with `next_retry_at` following exponential backoff (`15s * 2^(attempts - 1)` + jitter), up to `max_attempts = 5`.
  - **And** on the 5th failure, status becomes `DEAD_LETTER` with `dead_lettered_at` and `last_error` populated.
- **Given** a worker process crashes mid-job leaving `status = 'PROCESSING'` past `lease_expires_at`:
  - **When** the lease reaper runs, **Then** the stuck job is reclaimed to `PENDING` (or `DEAD_LETTER` if `attempts >= max_attempts`).
- **Given** 2 concurrent worker processes polling `outbox_jobs`, **Then** `FOR UPDATE SKIP LOCKED` ensures each job is executed by at most 1 worker.

### AC-06: Concurrent Refunds, Substitutions & Daily Payment Reconciliation
- **Given** a `CONFIRMED` order cancelled by customer before `slot.cutoff_at`, **Then** a full refund is issued and stock/slot capacity are released.
- **Given** an order with `amount_captured = 50.00` and `amount_refunded = 30.00`, **When** two concurrent refund requests for `€15.00` each arrive simultaneously, **Then** locking `payments` `FOR UPDATE` ensures only 1 succeeds (`amount_refunded = 45.00`) and the second fails with `422 (REFUND_EXCEEDS_CAPTURED_AMOUNT)`, preserving `SUM(refunds.amount) <= payment.amount_captured`.
- **Given** an item marked `OUT_OF_STOCK` or substituted with a cheaper product (€3.50 → €2.80), **Then** the partial refund equals the snapshotted net item price minus allocated discount (`€0.70` delta on substitution).
- **Given** daily `RECONCILE_STRIPE` job execution comparing Stripe settled charges/refunds against PostgreSQL `payments`/`refunds`, **When** totals match, **Then** `reconciliation_runs.status = 'MATCHED'`; **When** a discrepancy exists (e.g., manual Stripe dashboard refund), **Then** `reconciliation_runs.status = 'MISMATCH_FOUND'` and an admin alert is raised.

### AC-07: End-to-End Customer & Admin Journeys
- **Customer Web & Mobile**: Register → Search/Browse → Add to Cart → Apply Promo → Select Eircode-validated Delivery or Collection Slot → Pay via Stripe Test Card (3DS2) → Receive Email & FCM Push → Track Order.
- **Admin Portal**: Pick items → Record Substitution → Mark `PACKED` → Dispatch Delivery / Ready Collection → Complete Handover → Export Irish VAT Summary CSV reconciling to cent-level.

### AC-08: Customer Engagement, Marketing Consent & Notification Reliability
- **Given** a newly registered customer without explicit marketing opt-in, **Then** `marketing_email_consent == FALSE` and any marketing notification attempt (`PROMOTIONAL_OFFER`, `LOYALTY_ANNOUNCEMENT`, `SPECIAL_CAMPAIGN`) is suppressed without affecting `transactional_email_enabled`.
- **Given** a customer granting and subsequently withdrawing marketing email consent via `/account/notifications` or `POST /api/v1/notifications/consent`, **Then** `marketing_consent_history` appends immutable grant and withdrawal records with `consent_source`, an `audit_logs` entry (`MARKETING_CONSENT_UPDATED`) is recorded, future marketing dispatches stop immediately, and transactional emails (`ORDER_CONFIRMED`, `PAYMENT_ACTION_REQUIRED`, fulfilment/refund/return updates) continue sending.
- **Given** an order lifecycle or payment transition enqueuing an `outbox_jobs` email job, **When** `OutboxProcessorService` processes the job, **Then** it persists `notifications` intent (`uq_notifications_idempotency_key`), executes `EmailDispatcher` (`LoggingEmailDispatcher` in local/test; `SesEmailDispatcher` in production) outside an open database transaction, records `notification_delivery_attempts`, and retries transient failures with backoff up to `DEAD_LETTER`.
- **Given** a duplicate outbox event replay or concurrent worker claim, **Then** `FOR UPDATE SKIP LOCKED` and `uq_notifications_idempotency_key` prevent duplicate email delivery to the customer.
- **Given** a customer inspecting `GET /api/v1/notifications/history`, **Then** internal provider errors (`last_error`) and sensitive secrets (such as Click & Collect `pickup_code`) are excluded, while `STORE_MANAGER`+ users on `/admin/notifications` can inspect `last_error`, delivery attempts, and trigger a consent-checked retry (`PICKER_STAFF` receives `403`).
