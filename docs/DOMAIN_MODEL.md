# Domain Model — Grocery Commerce Platform

## 1. Domain Overview & Entity Relationships

The domain is partitioned into **16 cohesive modules** inside the modular monolith. All monetary values use `Decimal` (`EUR`), all tax rates use `Decimal(5, 4)`, and all weights/quantities use `Decimal(10, 3)` where fractional weights apply.

```mermaid
erDiagram
    USER ||--o| CUSTOMER_PROFILE : "has"
    USER ||--o{ REFRESH_TOKEN : "owns"
    USER ||--o{ DEVICE_TOKEN : "registers"
    CUSTOMER_PROFILE ||--o{ ADDRESS : "saves"
    CUSTOMER_PROFILE ||--o| CART : "owns"

    CATEGORY ||--o{ CATEGORY : "parent of"
    CATEGORY ||--o{ PRODUCT : "contains"
    TAX_CATEGORY ||--o{ PRODUCT : "taxes"
    PRODUCT ||--|| INVENTORY_ITEM : "tracks stock"
    PRODUCT ||--o{ INVENTORY_MOVEMENT : "logs"

    CART ||--o{ CART_ITEM : "contains"
    PRODUCT ||--o{ CART_ITEM : "referenced by"

    FULFILMENT_SLOT ||--o{ ORDER : "schedules"
    CUSTOMER_PROFILE ||--o{ ORDER : "places"
    PROMOTION ||--o{ ORDER : "discounts"
    ORDER ||--o{ ORDER_ITEM : "contains"
    ORDER ||--o{ ORDER_STATUS_HISTORY : "audits"
    ORDER ||--o{ STOCK_RESERVATION : "holds"
    ORDER ||--o{ PAYMENT : "paid by"
    PAYMENT ||--o{ REFUND : "refunded via"
    ORDER ||--o| DELIVERY_FULFILMENT : "dispatched via"
    ORDER ||--o| COLLECTION_FULFILMENT : "collected via"
    ORDER_ITEM ||--o| SUBSTITUTION_RECORD : "substituted by"
```

---

## 2. Order Lifecycle State Machine

Every order transitions strictly through validated state transitions recorded in `order_status_history`:

```mermaid
stateDiagram-v2
    [*] --> PENDING_PAYMENT : Checkout initiated (15m hold)
    PENDING_PAYMENT --> CONFIRMED : Stripe webhook payment_intent.succeeded
    PENDING_PAYMENT --> CANCELLED : Payment failed or 15m TTL expired
    CONFIRMED --> PICKING : Picker starts order
    CONFIRMED --> CANCELLED : Customer/Admin cancels before cutoff -> Full Refund
    PICKING --> PACKED : All items picked/weighed/substituted
    PICKING --> CANCELLED : Store cancels (all out of stock) -> Full Refund
    PACKED --> OUT_FOR_DELIVERY : Home delivery dispatched
    PACKED --> READY_FOR_COLLECTION : Store collection staged
    OUT_FOR_DELIVERY --> DELIVERED : Driver confirms drop-off
    READY_FOR_COLLECTION --> COLLECTED : Customer picks up order
    DELIVERED --> PARTIALLY_REFUNDED : Post-delivery refund issued
    COLLECTED --> PARTIALLY_REFUNDED : Post-collection refund issued
```

---

## 3. Detailed Specification of the 16 Business Modules

---

### Module 1: Authentication and Authorization (`auth`)
- **Responsibilities**: User registration, credential verification, JWT access/refresh token lifecycle, password reset, and role-based access control (RBAC).
- **Entities**:
  - `User` (`id`, `email`, `password_hash`, `role` [`CUSTOMER`, `PICKER_STAFF`, `STORE_MANAGER`, `ADMIN`], `is_active`, `email_verified_at`, `created_at`)
  - `RefreshToken` (`id`, `user_id`, `token_hash`, `expires_at`, `revoked_at`, `replaced_by_id`)
  - `PasswordResetToken` (`id`, `user_id`, `token_hash`, `expires_at`, `used_at`)
- **Relationships**: `User` 1:N `RefreshToken`; `User` 1:1 `CustomerProfile` (when role is `CUSTOMER`).
- **APIs**: `POST /auth/register`, `POST /auth/login`, `POST /auth/refresh`, `POST /auth/logout`, `POST /auth/password-reset/request`, `POST /auth/password-reset/confirm`, `GET /auth/me`.
- **Business Rules**:
  - Passwords hashed with Argon2id; minimum length 10 characters.
  - Access token TTL = 15 minutes; Refresh token TTL = 30 days with single-use rotation. Reuse of a revoked refresh token invalidates the entire token family for that user.
  - Inactive users cannot authenticate or refresh tokens.
- **Dependencies**: `notifications` (password reset email via outbox), `customers` (creates profile on customer registration).
- **Testing Requirements**: Unit tests for token rotation/reuse detection and password hashing; API/security tests for RBAC matrix enforcement across all 4 roles.

---

### Module 2: Customer Management (`customers`)
- **Responsibilities**: Manage shopper profiles, phone numbers, saved Irish delivery addresses (Eircode), substitution default preferences, and GDPR deletion/anonymization requests.
- **Entities**:
  - `CustomerProfile` (`id`, `user_id`, `first_name`, `last_name`, `phone`, `default_substitution_pref`, `marketing_opt_in`, `anonymized_at`)
  - `CustomerAddress` (`id`, `customer_id`, `label`, `line_1`, `line_2`, `city`, `county`, `eircode`, `delivery_notes`, `is_default`)
- **Relationships**: `CustomerProfile` 1:N `CustomerAddress`; `CustomerProfile` 1:N `Order`.
- **APIs**: `GET/PATCH /customers/me`, `GET/POST/PATCH/DELETE /customers/me/addresses`, `DELETE /customers/me` (GDPR anonymization).
- **Business Rules**:
  - Eircode normalized (uppercase, single space, e.g., `D02 X285`) and validated against standard Irish Eircode regex `^[AC-FHKNPRTV-Y0-9]{3}\s?[0-9AC-FHKNPRTV-Y]{4}$`.
  - Exactly one address per customer may have `is_default = true` (enforced via partial unique index).
  - GDPR deletion anonymizes PII (`first_name`, `last_name`, `email`, `phone`, addresses) while preserving financial/VAT order records required by Irish Revenue law (6-year retention).
- **Dependencies**: `auth`.
- **Testing Requirements**: Unit tests for Eircode validation; integration tests for partial unique default-address constraint and GDPR anonymization preserving order history integrity.

---

### Module 3: Product Catalogue (`catalogue`)
- **Responsibilities**: Manage grocery product master data, SKUs, barcodes (EAN-13), descriptions, images, allergen/dietary metadata, unit/weight specifications, and search indexing.
- **Entities**:
  - `Product` (`id`, `sku`, `barcode`, `name`, `slug`, `description`, `brand`, `category_id`, `tax_category_id`, `pricing_unit` [`UNIT`, `KG`], `unit_display_label` e.g. `"500g"` / `"1L"`, `estimated_weight_grams`, `deposit_amount_eur`, `allergens`, `dietary_tags`, `image_url`, `is_active`, `is_age_restricted`)
- **Relationships**: `Product` N:1 `Category`; `Product` N:1 `TaxCategory`; `Product` 1:1 `InventoryItem`.
- **APIs**: `GET /products`, `GET /products/{id}`, `POST/PATCH/DELETE /admin/products`, `POST /admin/products/{id}/image-upload-url`.
- **Business Rules**:
  - SKUs and slugs must be unique.
  - Products cannot be hard-deleted if referenced by historical orders; deactivation sets `is_active = false`.
  - Variable-weight products (`pricing_unit = KG`) must define `estimated_weight_grams > 0` for cart/checkout estimation.
- **Dependencies**: `categories`, `pricing_vat`, `inventory`.
- **Testing Requirements**: Integration tests for PostgreSQL full-text + trigram search (`pg_trgm`), pagination, filtering by dietary tags/category, and soft-deactivation.

---

### Module 4: Product Categories (`categories`)
- **Responsibilities**: Organize products into a clean 2-level hierarchy (Department → Category) for mobile/web navigation and promotional scoping.
- **Entities**:
  - `Category` (`id`, `parent_id`, `name`, `slug`, `image_url`, `sort_order`, `is_active`)
- **Relationships**: Self-referential `Category` (`parent_id` → `Category.id`); `Category` 1:N `Product`.
- **APIs**: `GET /categories`, `POST/PATCH/DELETE /admin/categories`.
- **Business Rules**:
  - Maximum nesting depth = 2 in MVP to keep mobile/web navigation crisp.
  - A category cannot be its own parent or form a cycle; cannot be deleted while active products reference it.
- **Dependencies**: None (leaf metadata module).
- **Testing Requirements**: Unit/integration tests for tree building, cycle prevention, and active-product deletion guard.

---

### Module 5: Product Pricing and VAT (`pricing_vat`)
- **Responsibilities**: Store configurable Irish VAT categories, manage product retail prices (VAT-inclusive EUR) and per-unit DRS deposits, compute line-item net, VAT, gross, and extended DRS deposit totals using exact `Decimal` math.
- **Entities**:
  - `TaxCategory` (`id`, `code`, `name`, `rate`, `is_active`) — rates are DB-configured (`NUMERIC(5, 4)`), never hardcoded.
  - `Product` pricing attributes (`unit_price_incl_vat`, `compare_at_price`, `deposit_amount_eur` [per-unit DRS deposit], `tax_category_id`).
- **Relationships**: `TaxCategory` 1:N `Product`; price/VAT mutations append an `AuditLog` entry (`before_state`, `after_state`).
- **APIs**: `PUT /admin/products/{id}/price`, `GET /admin/tax-categories`, `PATCH /admin/tax-categories/{id}`.
- **Business Rules**:
  - All prices are stored in `Decimal(12, 2)` EUR, inclusive of VAT (`>= 0`).
  - `products.deposit_amount_eur` is a **per-unit** deposit; `order_items.deposit_amount` is the **extended line total** (`deposit_amount_eur * ordered_qty`), carrying `0%` VAT and excluded from promotional discounts.
  - Backwards VAT extraction formula: `net = (gross / (1 + rate)).quantize(Decimal("0.01"), ROUND_HALF_UP)`, `vat = gross - net` (supporting configurable `LINE_LEVEL` vs `BUCKET_LEVEL` rounding in `store_settings.vat_rounding_mode`).
  - When an order is placed, unit price, allocated discount, tax category code, VAT rate, extracted VAT, and extended deposit amounts are **snapshotted** onto `order_items` so later price or tax changes never alter historical receipts.
- **Dependencies**: `catalogue`, `auth` (audit user ID).
- **Testing Requirements**: Unit tests for configurable VAT rates, rounding edge cases (`ROUND_HALF_UP`), mixed-VAT baskets, and DRS per-unit vs extended-line deposit math.

---

### Module 6: Inventory Management (`inventory`)
- **Responsibilities**: Maintain real-time stock quantities (`on_hand_qty`, `reserved_qty`), prevent overselling via global lock ordering and reservations, log all stock movements, and surface low-stock alerts.
- **Entities**:
  - `InventoryItem` (`product_id`, `on_hand_qty`, `reserved_qty`, `low_stock_threshold`, `version`, `updated_at`)
  - `StockReservation` (`id`, `order_id`, `product_id`, `qty`, `expires_at`, `status` [`ACTIVE`, `COMMITTED`, `RELEASED`, `EXPIRED`], `UNIQUE(order_id, product_id)`)
  - `InventoryMovement` (`id`, `product_id`, `delta_qty`, `reason` [`RESTOCK`, `STOCK_TAKE`, `ORDER_COMMIT`, `ORDER_CANCEL`, `DAMAGE`, `EXPIRY`], `reference_id`, `note`, `actor_user_id`, `created_at`)
- **Relationships**: `InventoryItem` 1:1 `Product`; `StockReservation` N:1 `Order`, N:1 `Product`.
- **APIs**: `GET /admin/inventory`, `POST /admin/inventory/{product_id}/adjust`, `POST /admin/inventory/bulk-import`, `GET /admin/inventory/{product_id}/movements`.
- **Business Rules**:
  - `available_qty = on_hand_qty - reserved_qty` must always remain `>= 0` (enforced by DB `CHECK (on_hand_qty >= 0 AND reserved_qty >= 0 AND reserved_qty <= on_hand_qty)`).
  - Global deadlock-free lock ordering: **`Order` → `FulfilmentSlot` → `InventoryItem` (`ORDER BY product_id ASC`) → `StockReservation` (`ORDER BY product_id ASC`)**.
  - Expired `ACTIVE` reservations (past 15-minute TTL) are released by the `RECOVER_STALE_PAYMENTS` recovery flow only after verifying Stripe PaymentIntent is not `succeeded`/`processing` and canceling it.
- **Dependencies**: `catalogue`.
- **Testing Requirements**: PostgreSQL integration tests for concurrent checkout of last available stock, reversed multi-product basket lock acquisition, checkout vs expiry race, payment webhook vs expiry race, and concurrent cancellation and inventory release.

---

### Module 7: Shopping Cart (`cart`)
- **Responsibilities**: Manage persistent customer carts, validate quantities against current stock availability, compute live estimated totals (subtotal, VAT breakdown, DRS deposit, promo preview), and merge guest cart items upon login.
- **Entities**:
  - `Cart` (`id`, `customer_id`, `promo_code`, `updated_at`)
  - `CartItem` (`id`, `cart_id`, `product_id`, `quantity`, `substitution_pref` [`ALLOW_SIMILAR`, `REFUND`])
- **Relationships**: `Cart` 1:1 `CustomerProfile`; `Cart` 1:N `CartItem`; `CartItem` N:1 `Product`.
- **APIs**: `GET /cart`, `POST /cart/items`, `PATCH /cart/items/{product_id}`, `DELETE /cart/items/{product_id}`, `POST /cart/merge`, `POST /cart/promo`, `DELETE /cart/promo`.
- **Business Rules**:
  - Inactive or out-of-stock products cannot be added; cart retrieval flags any items whose price changed or stock dropped below requested quantity since addition.
  - Cart stores product references + requested quantities only; authoritative prices are always recalculated live from `pricing_vat`.
- **Dependencies**: `customers`, `catalogue`, `pricing_vat`, `inventory`, `promotions`.
- **Testing Requirements**: Unit and API tests for add/update/remove, guest cart merge deduplication, and out-of-stock warnings.

---

### Module 8: Checkout (`checkout`)
- **Responsibilities**: Orchestrate pre-checkout validation (tax confirmation guard, address/Eircode, slot eligibility, minimum order, promo rules, stock), create pending order + atomic slot/stock reservations, calculate authoritative totals, and initialize Stripe PaymentIntents with idempotency and failure recovery.
- **Entities**:
  - `IdempotencyKey` (`id`, `key`, `user_id`, `endpoint`, `request_hash`, `status` [`IN_PROGRESS`, `COMPLETED`], `response_status`, `response_body`, `created_at`, `expires_at`)
  - `StoreSettings` (`id`, `store_name`, `min_order_eur`, `delivery_fee_eur`, `free_delivery_threshold_eur`, `collection_fee_eur`, `delivery_vat_mode`, `vat_rounding_mode`, `tax_config_confirmed`, `tax_confirmed_at`, `allowed_eircode_prefixes`)
- **Relationships**: Coordinates across `Cart`, `FulfilmentSlot`, `InventoryItem`, `Order`, `Payment`, and `Promotion`.
- **APIs**: `POST /checkout/preview`, `POST /checkout/confirm`.
- **Business Rules**:
  - Checkout is blocked (`422 TAX_CONFIGURATION_UNCONFIRMED`) unless `store_settings.tax_config_confirmed == TRUE` and `delivery_vat_mode` / `vat_rounding_mode` are explicitly configured.
  - `POST /checkout/confirm` requires `Idempotency-Key` header (`IN_PROGRESS` returns `409`, `COMPLETED` with same hash returns cached response, differing hash returns `422`).
  - Minimum order amount applies to merchandise subtotal (excluding delivery fee & DRS deposits).
  - **Tx1**: Inserts `Order` (`PENDING_PAYMENT`) first, then locks `FulfilmentSlot` → `InventoryItems (ORDER BY product_id ASC)` → inserts `StockReservations` (`ACTIVE`). If validation fails, `Tx1` rolls back cleanly. After `Tx1` commits, Stripe `PaymentIntent.create` uses deterministic `idempotency_key=f"pi_create_{order_id}"`: definitive Stripe rejections execute a lock-ordered compensating transaction (`Tx_Compensate`), whereas timeouts/5xx/uncertain status **never** release reservations (`503 PAYMENT_STATUS_UNCERTAIN`), preserving holds for retry or `RECOVER_STALE_PAYMENTS`.
- **Dependencies**: `cart`, `customers`, `slots`, `inventory`, `pricing_vat`, `promotions`, `orders`, `payments`.
- **Testing Requirements**: Integration tests for `tax_config_confirmed` guard, idempotency replay/`IN_PROGRESS`/conflict, slot full rejection, definitive Stripe rejection compensating transaction, and uncertain Stripe status hold preservation.

---

### Module 9: Orders (`orders`)
- **Responsibilities**: Manage the authoritative order aggregate, line-item snapshots, auditable status transitions, customer cancellation before cutoff, picking & substitution recording, and reconciliation.
- **Entities**:
  - `Order` (`id`, `order_number`, `customer_id`, `slot_id`, `promotion_id`, `fulfilment_type` [`DELIVERY`, `COLLECTION`], `status`, `subtotal_incl_vat`, `discount_amount`, `delivery_fee_incl_vat`, `delivery_fee_vat`, `deposit_total`, `vat_total`, `total_amount`, `customer_notes`, `version`, `created_at`)
  - `OrderItem` (`id`, `order_id`, `product_id`, `product_name_snapshot`, `sku_snapshot`, `tax_category_code_snapshot`, `pricing_unit`, `ordered_qty`, `picked_qty`, `actual_weight_grams`, `unit_price_incl_vat`, `discount_allocated`, `vat_rate`, `vat_amount`, `deposit_amount` [extended line deposit], `line_total`, `substitution_pref`, `pick_status` [`PENDING`, `PICKED`, `SUBSTITUTED`, `OUT_OF_STOCK`])
  - `SubstitutionRecord` (`id`, `order_item_id`, `original_product_id`, `substitute_product_id`, `substitute_name_snapshot`, `original_unit_price`, `substitute_unit_price`, `refund_delta_eur`, `picker_user_id`, `created_at`)
  - `OrderStatusHistory` (`id`, `order_id`, `from_status`, `to_status`, `changed_by_user_id`, `reason`, `created_at`)
- **Relationships**: `Order` 1:N `OrderItem`, 1:N `OrderStatusHistory`, 1:1 `DeliveryFulfilment` or `CollectionFulfilment`.
- **APIs**: `GET /orders`, `GET /orders/{id}`, `POST /orders/{id}/cancel`, `GET /admin/orders`, `PATCH /admin/orders/{id}/status`, `POST /admin/orders/{id}/items/{item_id}/pick`, `POST /admin/orders/{id}/items/{item_id}/substitute`.
- **Business Rules**:
  - Strict finite state machine: invalid transitions raise `InvalidOrderStateTransitionError`.
  - Self-service cancellation permitted only when `status == CONFIRMED` and `now() < slot.cutoff_at`, acquiring locks in global lock order (`Order` → `FulfilmentSlot` → `InventoryItems ASC` → `StockReservations ASC`).
  - Picking reconciliation: if item is `OUT_OF_STOCK` (and `REFUND` preference) or substituted with a cheaper item, automatically trigger partial refund calculation upon `PACKED` completion (complex loose variable-weight settlement is excluded from MVP unless `OQ-05` is approved).
- **Dependencies**: `inventory`, `payments`, `slots`, `notifications`.
- **Testing Requirements**: State machine transition matrix tests, partial refund math tests on out-of-stock/substitution items, concurrent cancellation & inventory release tests.

---

### Module 10: Payments and Refunds (`payments`)
- **Responsibilities**: Abstract Stripe PaymentIntent creation/retrieval/cancellation, full and partial refunds, idempotent webhook signature verification, post-commit webhook event tracking, stale payment recovery, and daily reconciliation.
- **Entities**:
  - `Payment` (`id`, `order_id`, `stripe_payment_intent_id`, `status` [`REQUIRES_PAYMENT`, `AUTHORIZED`, `SUCCEEDED`, `FAILED`, `CANCELLED`, `PARTIALLY_REFUNDED`, `REFUNDED`], `amount_authorized`, `amount_captured`, `amount_refunded`, `currency`, `created_at`)
  - `Refund` (`id`, `payment_id`, `order_id`, `stripe_refund_id`, `amount`, `reason`, `status` [`PENDING`, `SUCCEEDED`, `FAILED`], `initiated_by_user_id`, `created_at`)
  - `WebhookEvent` (`id`, `stripe_event_id`, `event_type`, `payload_hash`, `status` [`RECEIVED`, `PROCESSED`, `FAILED`], `received_at`, `processed_at`)
- **Relationships**: `Payment` 1:1 `Order`; `Payment` 1:N `Refund`.
- **APIs**: `POST /webhooks/stripe`, `POST /admin/orders/{id}/refunds`, `GET /admin/payments`.
- **Business Rules**:
  - Raw request body + `Stripe-Signature` must pass `stripe.Webhook.construct_event` before any DB update.
  - `webhook_events` records `status = 'RECEIVED'` with `processed_at = NULL`; `status = 'PROCESSED'` and `processed_at = now()` are committed **only** after associated order/payment/inventory changes succeed.
  - Refund creation locks the `payments` row `FOR UPDATE`, verifies `SUM(refunds.amount WHERE status IN ('PENDING', 'SUCCEEDED')) + new_amount <= payment.amount_captured`, and updates `payments.amount_refunded` under the lock.
- **Dependencies**: `orders`, `inventory` (on payment confirmation/recovery), `notifications`.
- **Testing Requirements**: Mocked Stripe gateway + real signature verification tests, post-commit `processed_at` rollback/retry tests, duplicate webhook idempotency tests, concurrent refund race tests under `payments` row lock, and stale `PENDING_PAYMENT` recovery tests.

---

### Module 11: Home Delivery (`delivery`)
- **Responsibilities**: Store delivery destination snapshots, validate Eircode serviceability, manage dispatch manifests, and track home delivery lifecycle (`PENDING` → `OUT_FOR_DELIVERY` → `DELIVERED` / `FAILED`).
- **Entities**:
  - `DeliveryFulfilment` (`id`, `order_id`, `recipient_name`, `phone`, `line_1`, `line_2`, `city`, `county`, `eircode`, `delivery_notes`, `driver_name`, `status` [`PENDING`, `OUT_FOR_DELIVERY`, `DELIVERED`, `FAILED`], `pii_masked_at`, `dispatched_at`, `delivered_at`)
- **Relationships**: `DeliveryFulfilment` 1:1 `Order`.
- **APIs**: `GET /admin/deliveries/manifest?slot_id=...`, `PATCH /admin/deliveries/{order_id}/dispatch`, `PATCH /admin/deliveries/{order_id}/complete`.
- **Business Rules**:
  - Address is snapshotted onto `DeliveryFulfilment` at checkout so later edits to `CustomerAddress` do not mutate active deliveries.
  - Only orders in `PACKED` status can move to `OUT_FOR_DELIVERY`.
- **Dependencies**: `orders`, `customers`, `notifications`.
- **Testing Requirements**: Eircode eligibility tests; manifest filtering by slot; delivery state transition tests.

---

### Module 12: Store Collection (`collection`)
- **Responsibilities**: Manage Click & Collect staging, generate customer pickup codes, and confirm handover at the store collection desk.
- **Entities**:
  - `CollectionFulfilment` (`id`, `order_id`, `pickup_code`, `staging_zone` e.g. `"Chiller A"`, `"Ambient 2"`, `status` [`STAGING`, `READY`, `COLLECTED`], `ready_at`, `collected_at`, `verified_by_user_id`)
- **Relationships**: `CollectionFulfilment` 1:1 `Order`.
- **APIs**: `GET /admin/collections?slot_id=...`, `PATCH /admin/collections/{order_id}/ready`, `POST /admin/collections/{order_id}/collect`.
- **Business Rules**:
  - Generates a short human-readable 6-character alphanumeric `pickup_code` unique among active orders.
  - Staff confirms `pickup_code` before marking `COLLECTED`.
- **Dependencies**: `orders`, `notifications`.
- **Testing Requirements**: Pickup code generation uniqueness tests; status transition tests.

---

### Module 13: Delivery Slot Management (`slots`)
- **Responsibilities**: Generate and manage recurring and ad-hoc time windows for both `DELIVERY` and `COLLECTION`, enforce slot capacity (`reserved_count < max_orders`) and cutoff times.
- **Entities**:
  - `SlotTemplate` (`id`, `slot_type` [`DELIVERY`, `COLLECTION`], `day_of_week`, `start_time`, `end_time`, `default_max_orders`, `cutoff_minutes_before`, `is_active`)
  - `FulfilmentSlot` (`id`, `slot_type`, `slot_date`, `starts_at`, `ends_at`, `cutoff_at`, `max_orders`, `reserved_count`, `is_blocked`)
- **Relationships**: `FulfilmentSlot` 1:N `Order`.
- **APIs**: `GET /slots?type=DELIVERY&from=...&to=...`, `POST/PATCH /admin/slots`, `POST /admin/slots/generate`.
- **Business Rules**:
  - DB `CHECK (reserved_count >= 0 AND reserved_count <= max_orders)` prevents overbooking even under concurrent checkouts.
  - Slots past `cutoff_at` or marked `is_blocked = true` are hidden from checkout selection.
- **Dependencies**: None (referenced by `checkout` and `orders`).
- **Testing Requirements**: Concurrent slot booking integration test verifying `max_orders` is never exceeded; cutoff boundary tests.

---

### Module 14: Notifications (`notifications`)
- **Responsibilities**: Reliable asynchronous dispatch of push notifications (FCM), transactional emails (SES), and scheduled recovery/reconciliation tasks via a PostgreSQL-backed outbox queue, plus FCM device token management.
- **Entities**:
  - `DeviceToken` (`id`, `user_id`, `platform` [`ANDROID`, `IOS`], `fcm_token`, `is_active`, `last_seen_at`)
  - `OutboxJob` (`id`, `job_type` [`SEND_EMAIL`, `SEND_PUSH`, `RECOVER_STALE_PAYMENTS`, `RECONCILE_STRIPE`], `dedupe_key`, `payload`, `status` [`PENDING`, `PROCESSING`, `SENT`, `DEAD_LETTER`], `attempts`, `max_attempts`, `next_retry_at`, `locked_by`, `locked_at`, `lease_expires_at`, `dead_lettered_at`, `last_error`, `created_at`)
- **Relationships**: `DeviceToken` N:1 `User`.
- **APIs**: `POST /notifications/devices`, `DELETE /notifications/devices/{token}`.
- **Business Rules**:
  - Outbox jobs are inserted **inside the same database transaction** as order confirmation/status change so notifications are never lost or sent for rolled-back transactions.
  - Invalid/unregistered FCM tokens returned by Firebase are automatically deactivated.
  - Workers claim batches with `FOR UPDATE SKIP LOCKED`, 30s execution timeout, 120s lease, exponential backoff up to `max_attempts = 5` before transitioning to `DEAD_LETTER`, plus a 60s lease reaper for stuck `PROCESSING` jobs.
- **Dependencies**: `auth`.
- **Testing Requirements**: Unit tests with mocked FCM/SES adapters; worker retry, `SKIP LOCKED` concurrency, `DEAD_LETTER`, and lease-reaper recovery tests.

---

### Module 15: Promotions and Discounts (`promotions`) — Enhanced in Increment 3G.8
- **Responsibilities**: Manage promotional discount codes, validate eligibility rules (date range, minimum spend, usage limits per user and globally), expose active customer-discoverable offers, inspect promotion redemption ledgers, and calculate deterministic discount allocations across mixed-VAT baskets.
- **Entities**:
  - `Promotion` (`id`, `code`, `discount_type` [`PERCENTAGE`, `FIXED_AMOUNT`], `discount_value`, `min_order_eur`, `max_discount_eur`, `max_total_uses`, `max_uses_per_customer`, `current_uses`, `starts_at`, `ends_at`, `is_active`; derived `lifecycle_status` [`LIVE`, `SCHEDULED`, `EXPIRED`, `EXHAUSTED`, `INACTIVE`])
  - `PromotionRedemption` (`id`, `promotion_id`, `customer_id`, `order_id`, `discount_applied_eur`, `created_at`)
- **Relationships**: `Promotion` 1:N `PromotionRedemption`; `Promotion` 1:N `Order`.
- **APIs**: `GET /promotions/active`, `POST /promotions/validate`, `GET/POST /admin/promotions`, `GET/PATCH /admin/promotions/{promotion_id}`, `GET /admin/promotions/{promotion_id}/redemptions`.
- **Business Rules**:
  - Promo codes are case-insensitive (normalized uppercase).
  - Discounts apply to eligible merchandise subtotal **only** — never to DRS deposits or delivery fees.
  - In mixed-VAT baskets, discount is apportioned proportionally across merchandise `order_items` using the largest-remainder method so `SUM(discount_allocated) == discount_amount` to the exact cent.
  - Admin updates cannot reduce `max_total_uses` below `current_uses` (`INVALID_PROMOTION_LIMIT`), though `max_total_uses == current_uses` is valid to cap an active campaign at its current redemption count.
  - `GET /promotions/active` lists only currently `LIVE` codes (`is_active`, within `[starts_at, ends_at)`, global uses remaining), optionally enriched with authenticated customer redemption counts without exposing global usage metrics.
  - Admin promotion CRUD and redemption ledger access are restricted strictly to `STORE_MANAGER` and `ADMIN` (`PICKER_STAFF` receives `403`).
- **Dependencies**: `customers`, `orders`.
- **Testing Requirements**: Unit, API, and PostgreSQL integration tests for percentage cap, minimum spend, expiry, per-customer and global redemption limits, `max_total_uses >= current_uses` update guard, largest-remainder proportional VAT apportionment, active promotion discovery, and redemption ledger pagination.

---

### Module 16: Administration and Reporting (`admin_reporting`)
- **Responsibilities**: Expose operational dashboards, picking/dispatch queues, VAT & revenue summaries (CSV export for Irish accounting), daily Stripe reconciliation (`reconciliation_runs`), dead-letter inspection, low-stock reports, and immutable admin audit logs.
- **Entities**:
  - `AuditLog` (`id`, `actor_user_id`, `actor_role`, `action`, `entity_type`, `entity_id`, `before_state`, `after_state`, `ip_address`, `request_id`, `created_at`)
  - `ReconciliationRun` (`id`, `period_start`, `period_end`, `stripe_net_eur`, `ledger_net_eur`, `discrepancy_count`, `discrepancies_json`, `status` [`MATCHED`, `MISMATCH_FOUND`], `created_at`)
- **Relationships**: `AuditLog` N:1 `User`.
- **APIs**: `GET /admin/reports/daily-sales`, `GET /admin/reports/vat-summary?from=...&to=...&format=csv`, `GET /admin/reports/reconciliation`, `GET /admin/reports/low-stock`, `GET /admin/audit-logs`, `GET/PATCH /admin/settings`.
- **Business Rules**:
  - Reports read strictly from confirmed/completed orders and refund records.
  - VAT report groups net sales and VAT collected by configurable `tax_categories` minus refunded VAT.
  - All admin write actions (price/VAT updates, stock adjustments, refunds, slot overrides, promo creation, store settings, GDPR anonymization) write an append-only `AuditLog` row in the same transaction.
- **Dependencies**: `orders`, `payments`, `inventory`, `pricing_vat`, `auth`.
- **Testing Requirements**: Integration tests verifying VAT summary CSV totals reconcile exactly to sum of `order_items` minus `refunds`, `reconciliation_runs` mismatch detection, and append-only `audit_logs` enforcement.

---

### Module 17: Suppliers, Purchase Orders & Goods Receiving (`purchasing`) — Increment 3G.5
- **Responsibilities**: Manage store suppliers and supplier-product sourcing terms, create and review draft purchase orders (including from low-stock replenishment needs), manually submit POs to suppliers, record full or partial goods receipts (`GRN`), and close remaining short-delivered quantities safely into `RECEIVED`.
- **Entities**:
  - `Supplier` (`id`, `code`, `name`, `contact_name`, `email`, `phone`, `lead_time_days`, `is_active`, `notes`)
  - `SupplierProduct` (`id`, `supplier_id`, `product_id`, `supplier_sku`, `unit_cost_excl_vat`, `min_order_qty`, `case_size`, `is_preferred`, `is_active`)
  - `PurchaseOrder` (`id`, `po_number`, `supplier_id`, `status` [`DRAFT`, `SUBMITTED`, `PARTIALLY_RECEIVED`, `RECEIVED`, `CANCELLED`], `expected_delivery_at`, `submitted_at`, `submitted_by_user_id`, `closed_short_at`, `closed_short_by_user_id`, `closed_short_reason`, `received_at`, `version`)
  - `PurchaseOrderItem` (`id`, `purchase_order_id`, `product_id`, `sku_snapshot`, `product_name_snapshot`, `pricing_unit_snapshot`, `unit_display_label_snapshot`, `supplier_sku_snapshot`, `unit_cost_excl_vat_snapshot`, `ordered_qty`, `accepted_qty`, `damaged_qty`, `rejected_qty`, `short_closed_qty`, `outstanding_qty`)
  - `GoodsReceipt` (`id`, `receipt_number`, `purchase_order_id`, `idempotency_key`, `request_hash`, `received_by_user_id`, `notes`, `received_at`)
  - `GoodsReceiptItem` (`id`, `goods_receipt_id`, `purchase_order_item_id`, `product_id`, `accepted_qty`, `damaged_qty`, `rejected_qty`, `note`)
- **Relationships**: `Supplier` 1:N `SupplierProduct`; `Supplier` 1:N `PurchaseOrder`; `PurchaseOrder` 1:N `PurchaseOrderItem`; `PurchaseOrder` 1:N `GoodsReceipt`; `GoodsReceipt` 1:N `GoodsReceiptItem`; `GoodsReceipt` 1:N `InventoryMovement` (`reason = RESTOCK`, `reference_id = receipt.id`).
- **APIs**: `GET/POST /admin/suppliers`, `PATCH /admin/suppliers/{supplier_id}`, `GET/PUT/DELETE /admin/suppliers/{supplier_id}/products`, `GET/POST /admin/purchase-orders`, `GET/PATCH /admin/purchase-orders/{po_id}`, `POST /admin/purchase-orders/from-low-stock`, `POST /admin/purchase-orders/{po_id}/submit`, `POST /admin/purchase-orders/{po_id}/cancel`, `POST /admin/purchase-orders/{po_id}/receive`, `POST /admin/purchase-orders/{po_id}/close-short`.
- **Business Rules**:
  - Restricted strictly to `STORE_MANAGER` and `ADMIN` across BFF and backend API (`PICKER_STAFF` excluded).
  - Unit cost is copied from `SupplierProduct.unit_cost_excl_vat` (or explicit manager override) into `PurchaseOrderItem.unit_cost_excl_vat_snapshot` when the PO line is created/updated; subsequent supplier catalog price changes never mutate historical POs.
  - Drafts generated from low-stock data are always saved in `DRAFT` status and require explicit manual manager review/submission (`POST /submit`).
  - Only `accepted_qty` increases `inventory_items.on_hand_qty` and appends a `RESTOCK` movement in `inventory_movements` referencing both the goods receipt (`reference_id = receipt.id`) and originating PO (`note`); `damaged_qty` and `rejected_qty` are recorded separately and never add available stock.
  - Line invariant: `accepted_qty + short_closed_qty + outstanding_qty = ordered_qty`.
  - When short-delivered, a manager can either keep `PARTIALLY_RECEIVED` open for follow-up deliveries or invoke explicit `CLOSE_SHORT` (`reason` required, capturing user & timestamp, zero stock movement) to close all `outstanding_qty` into `short_closed_qty` and transition the PO to `RECEIVED`.
  - Goods receipt processing acquires `SELECT ... FOR UPDATE` on `purchase_orders` → `purchase_order_items (ORDER BY product_id ASC)` → `inventory_items (ORDER BY product_id ASC)` and enforces `(purchase_order_id, idempotency_key)` uniqueness so repeated requests never double-count inventory. Receipt lines, inventory updates, movement ledger rows, PO status transitions, and `AuditLog` entries commit or roll back atomically.
- **Exclusions**: Supplier portal login/EDI integrations and supplier accounts-payable/AP invoice matching are excluded.
- **Dependencies**: `catalogue`, `inventory`, `admin_reporting`, `audit`, `auth`.
- **Testing Requirements**: Unit, API RBAC (`PICKER_STAFF` denied, `STORE_MANAGER`/`ADMIN` allowed), idempotent receipt replay, concurrent receipt locking, short closure, and end-to-end low-stock → draft PO → partial receipt → `CLOSE_SHORT` PostgreSQL & Playwright verification.

---

### Module 18: Customer Refunds, Return Requests & Inspection Restocking (`returns_refunds`) — Increment 3G.7
- **Responsibilities**: Provide a commercial refund-request and approval workflow alongside an independent physical return-authorization, receipt, and post-inspection restocking workflow on delivered/collected orders while keeping `payments`/`refunds` as the single authoritative financial ledger and `OrderDetailResponse` unchanged.
- **Separation of Concepts**:
  - **Financial Refund Ledger (`RefundModel` in `payments`)**: Immutable Stripe refund execution record (`PENDING`, `SUCCEEDED`, `FAILED`), lease-protected against `payments.amount_captured` and reconciled by webhooks and `recover_stale_payments`.
  - **Refund Request (`RefundRequest` / `RefundRequestItem`)**: Customer claim or store-approved reimbursement request (`REQUESTED`, `UNDER_REVIEW`, `APPROVED`, `REFUNDED`, `REJECTED`, `CANCELLED`). May be approved **without** any physical return (e.g., missing/spoiled items) or optionally tied to a physical `ReturnRequest` via `requires_return`.
  - **Physical Return (`ReturnRequest` / `ReturnItem`)**: Reverse-logistics lifecycle (`REQUESTED`, `AUTHORIZED`, `RECEIVED`, `INSPECTED`, `REJECTED`, `CANCELLED`). Tracks requested, received, and inspection disposition quantities (`restockable_qty`, `damaged_qty`, `disposed_qty`). **Does not automatically trigger payment or alter stock until inspected.**
- **Entities**:
  - `RefundRequest` (`id`, `request_number`, `order_id`, `customer_id`, `requested_by_user_id`, `status`, `reason_code`, `reason`, `requires_return`, `requested_amount`, `approved_amount`, `refund_id`, `approval_idempotency_key`, `reviewed_by_user_id`, `reviewed_at`, `approved_by_user_id`, `approved_at`, `rejected_by_user_id`, `rejected_at`, `cancelled_by_user_id`, `cancelled_at`, `resolution_note`, `version`)
  - `RefundRequestItem` (`id`, `refund_request_id`, `order_item_id`, `product_id`, `requested_qty`, `requested_amount`, `approved_amount`, `reason`)
  - `ReturnRequest` (`id`, `return_number`, `order_id`, `customer_id`, `refund_request_id`, `requested_by_user_id`, `return_method` [`IN_STORE_DROP_OFF`, `DRIVER_PICKUP`], `status`, `reason`, `receive_idempotency_key`, `inspect_idempotency_key`, `authorized_by_user_id`, `authorized_at`, `received_by_user_id`, `received_at`, `inspected_by_user_id`, `inspected_at`, `rejected_by_user_id`, `rejected_at`, `cancelled_by_user_id`, `cancelled_at`, `notes`, `inspection_notes`, `version`)
  - `ReturnItem` (`id`, `return_id`, `order_item_id`, `product_id`, `sku_snapshot`, `product_name_snapshot`, `pricing_unit_snapshot`, `requested_qty`, `received_qty`, `restockable_qty`, `damaged_qty`, `disposed_qty`, `inspection_note`)
- **State Transitions**:
  - `RefundRequestStatus`:
    - `REQUESTED` → `UNDER_REVIEW` | `APPROVED` | `REJECTED` | `CANCELLED` (customer cancellation allowed **only** in `REQUESTED`).
    - `UNDER_REVIEW` → `APPROVED` | `REJECTED` | `CANCELLED` (manager cancellation/rejection).
    - `APPROVED` → `REFUNDED` once the linked `RefundModel` reaches `SUCCEEDED` (immediately or via retry/webhook/`recover_stale_payments`). Terminal states: `REFUNDED`, `REJECTED`, `CANCELLED`.
  - `ReturnStatus`:
    - `REQUESTED` → `AUTHORIZED` | `REJECTED` | `CANCELLED` (customer cancellation allowed in `REQUESTED` or `AUTHORIZED` before receipt).
    - `AUTHORIZED` → `RECEIVED` | `CANCELLED`. (Managers may also log an in-store walk-in/driver return directly into `RECEIVED`).
    - `RECEIVED` → `INSPECTED`. Terminal states: `INSPECTED`, `REJECTED`, `CANCELLED`.
- **Invariants & Edge-Case Rules**:
  - **Eligibility & Separation from Pre-Fulfilment Cancels**: Only orders in `DELIVERED`, `COLLECTED`, or `PARTIALLY_REFUNDED` may create refund requests or returns; refund requests also require a captured payment (`SUCCEEDED` or `PARTIALLY_REFUNDED`).
  - **Partial Refunds & Cumulative Cap Safety**: Itemized claims cap against net fulfilled line value minus `SubstitutionRecord.refund_delta_eur`. Before inserting `RefundModel` or calling Stripe, approval acquires `FOR UPDATE` on `refund_requests` → `payments` → `refunds` and enforces `approved_amount + SUM(refunds.amount WHERE status IN ('PENDING', 'SUCCEEDED')) <= payment.amount_captured`. Concurrent approvals for the same request fail with `409`; concurrent approvals across separate requests/manual refunds cannot exceed `amount_captured`.
  - **Partial Returns & Substitution Resolution**: Fulfilled line qty is `0` for `OUT_OF_STOCK`, else `picked_qty ?? ordered_qty`; for `SUBSTITUTED` lines, physical return/restock targets `substitute_product_id`. Active (`REQUESTED`/`AUTHORIZED`) returns reserve `requested_qty`, whereas `RECEIVED`/`INSPECTED` consume `received_qty` (`0 < received_qty <= requested_qty`), ensuring cumulative returned units never exceed `fulfilled_qty` while supporting partial physical hand-ins.
  - **Rejection & Cancellation**: Rejected or cancelled refund requests never create `RefundModel` rows and consume zero refundable balance. Rejected or cancelled returns release reserved `requested_qty` and never affect inventory. If `requires_return = true`, `approve` is blocked (`409 RETURN_REQUIRED_BEFORE_REFUND`) until a linked non-cancelled/non-rejected return is `RECEIVED` or `INSPECTED`.
  - **Inspection & Inventory Restock**: Only `STORE_MANAGER` and `ADMIN` can authorize, reject, receive, or inspect returns (`PICKER_STAFF` receives `403`). On `inspect`, each line must satisfy `restockable_qty + damaged_qty + disposed_qty == received_qty`. Locking `inventory_items` in deterministic `product_id ASC` order, **only `restockable_qty > 0`** increases `inventory_items.on_hand_qty` and inserts `InventoryMovement` with `reason = RETURN_RESTOCK` (`reference_id = return.id`); `damaged_qty` and `disposed_qty` never increase or decrease inventory.
  - **Duplicate Requests, Stripe Failures & Recoverability**: `approve`, `receive`, and `inspect` require `Idempotency-Key`. For `approve`, `Tx1` persists `IdempotencyKey`, `RefundModel(PENDING)` with a 120s lease, `refund_request.refund_id`, `approval_idempotency_key`, and `status = APPROVED` *before* calling Stripe with stable `idempotency_key = f"refund_{refund.id}"`. On `5xx`/timeout (`503 REFUND_STATUS_UNCERTAIN`), lease is released and callers may replay the same `Idempotency-Key` or invoke `POST /admin/refund-requests/{id}/retry-refund` (or let `charge.refunded` webhook / `recover_stale_payments` finalize `RefundModel -> SUCCEEDED` and `RefundRequest -> REFUNDED` with zero duplicate payouts). If Stripe declines (`422 REFUND_REJECTED`), `RefundModel` transitions to `FAILED`, freeing the balance so the manager can retry or adjust; if Stripe returns a cent mismatch, `RefundModel` is quarantined (`quarantine:amount_mismatch`, `409`).
- **Dependencies**: `orders`, `payments`, `inventory`, `audit`, `notifications`, `auth`.
- **Testing Requirements**: Unit state machine & invariant tests, service concurrency & Stripe timeout/webhook/recovery tests, API RBAC & IDOR tests (`CUSTOMER` own-order isolation, `PICKER_STAFF` `403`), PostgreSQL integration tests (Alembic constraint for `RETURN_RESTOCK`, row locking, partial refunds/returns), BFF + UI Vitest tests, and Playwright E2E journeys.

---

### Module 19: Customer Loyalty & Rewards (`loyalty`) — Increment 3G.9
- **Responsibilities**: Manage configurable store-wide loyalty earning/redemption rules, maintain per-customer loyalty accounts (`points_balance`) and immutable append-only points transaction ledgers (`loyalty_transactions`), support concurrent-safe checkout redemption tracked separately from promotional discounts, award earned points on completed orders (`DELIVERED` / `COLLECTED`), restore redeemed points on pre-delivery cancellations, reverse earned points proportionally on monetary refunds, and provide `STORE_MANAGER`+ customer wallet inspection & audited manual point adjustments.
- **Entities**:
  - `LoyaltyConfig` (`id = 1`, `is_enabled`, `earn_points_per_eur`, `redeem_points_per_eur`, `min_redeem_points`, `max_redeem_pct_of_merchandise`, `updated_by_user_id`, `updated_at`)
  - `LoyaltyAccount` (`id`, `customer_id` [1:1 unique], `points_balance`, `lifetime_points_earned`, `lifetime_points_redeemed`, `version`, `created_at`, `updated_at`)
  - `LoyaltyTransaction` (`id`, `account_id`, `customer_id`, `transaction_type` [`EARN`, `REDEEM`, `REDEEM_RESTORE`, `EARN_REVERSAL`, `ADMIN_ADJUSTMENT`], `points_delta`, `balance_after`, `qualifying_amount_eur`, `order_id`, `refund_id`, `idempotency_key`, `actor_user_id`, `reason`, `created_at`)
- **Relationships**: `CustomerProfile` 1:1 `LoyaltyAccount`; `LoyaltyAccount` 1:N `LoyaltyTransaction`; `Order` 0:N `LoyaltyTransaction`; `Refund` 0:1 `LoyaltyTransaction` (`EARN_REVERSAL`).
- **APIs**: `GET /loyalty/account`, `GET /loyalty/transactions`, `POST /checkout/preview`, `POST /checkout/confirm`, `GET/PATCH /admin/loyalty/config`, `GET /admin/loyalty/customers`, `GET /admin/loyalty/customers/{customer_id}`, `POST /admin/loyalty/customers/{customer_id}/adjustments`.
- **Business Rules**:
  - **Qualifying Earn Base**: Points are earned **strictly** on net fulfilled merchandise value after promotional discounts **and** after loyalty redemption discounts, **excluding DRS deposits and delivery fees**, minus any pre-completion picking adjustment refunds. Formula: `floor(eligible_merchandise_eur * earn_points_per_eur)`.
  - **Qualifying Completion State**: `EARN` points are credited **only** when an order transitions to `DELIVERED` or `COLLECTED` — never at `PENDING_PAYMENT`, checkout, or payment capture. Enforced idempotently with a partial unique index `(order_id) WHERE transaction_type = 'EARN'`.
  - **Separate Tracking & Discount Stacking**: `orders.discount_amount` holds promotional discounts only; `orders.loyalty_points_redeemed` and `orders.loyalty_discount_amount` track redeemed loyalty points separately. Loyalty discounts apply solely to remaining merchandise (`subtotal_incl_vat - promo_discount`), never DRS deposits or delivery fees, and feed into VAT extraction proportionally while preserving Stripe's €0.50 minimum charge floor when payable > €0.
  - **Concurrent Double-Spend Prevention**: In `CheckoutService._run_phase_a_tx1`, locking `loyalty_accounts FOR UPDATE` before `INSERT INTO orders`, validating `points_balance >= points_to_redeem`, deducting `points_balance`, and appending a `REDEEM` transaction guarantees concurrent checkouts cannot double-spend points.
  - **Cancellations & Refunds Reversal**:
    - Pre-delivery cancellation (`PENDING_PAYMENT` expiry/failure or `CONFIRMED`/`PICKING` cancellation) restores redeemed points idempotently via `REDEEM_RESTORE` (`UNIQUE(order_id) WHERE transaction_type = 'REDEEM_RESTORE'`); no `EARN` ever occurred.
    - Committed monetary refunds (`RefundStatus.SUCCEEDED`, across picking/cancel/manual/3G.7/webhook/reconciliation) append a proportional `EARN_REVERSAL` (`UNIQUE(refund_id) WHERE transaction_type = 'EARN_REVERSAL'`) capped at the order's remaining un-reversed earned points; physical returns without a monetary refund never double-reverse points. If a customer already spent earned points prior to refund, `points_balance` reflects the negative clawback while redeemable balance exposes `max(0, points_balance)`.
  - **Immutable Ledger & RBAC**: `loyalty_transactions` is strictly append-only. All admin loyalty config updates, customer ledger queries, and manual adjustments (`Idempotency-Key` + mandatory reason + `AuditLog`) are restricted strictly to `STORE_MANAGER` and `ADMIN` (`PICKER_STAFF` receives `403`).
- **Dependencies**: `customers`, `orders`, `payments`, `promotions`, `pricing_vat`, `delivery`, `collection`, `returns_refunds`, `audit`, `auth`.
- **Testing Requirements**: Unit calculator/reversal math & state rules, service concurrency & double-spend/idempotency tests, API RBAC & IDOR tests, PostgreSQL row-lock & migration invariant tests, BFF/UI Vitest tests, and Playwright E2E journeys.

---

### Module 20: Customer Engagement & Notification Platform (`notifications`) — Increment 3G.10
- **Responsibilities**: Manage customer notification preferences and explicit marketing email opt-in/opt-out consent with immutable consent audit history, persist transactional and consent-gated marketing email intents via the existing `outbox_jobs` transactional outbox, render responsive branded transactional vs. marketing emails, execute 3-phase external email dispatch without holding DB transactions open, track delivery attempts, and provide `STORE_MANAGER`+ operational monitoring and safe manual retries.
- **Entities**:
  - `CustomerNotificationPreferenceModel` (`customer_notification_preferences`: `customer_id`, `transactional_email_enabled`, `marketing_email_consent`, `consent_granted_at`, `consent_withdrawn_at`, `consent_source`, `push_notifications_supported` [always `false` placeholder], timestamps)
  - `MarketingConsentHistoryModel` (`marketing_consent_history`: append-only consent change log enforced by PostgreSQL trigger `trg_marketing_consent_history_immutable`)
  - `NotificationModel` (`notifications`: `id`, `customer_id`, `order_id`, `refund_request_id`, `return_id`, `outbox_job_id`, `category` [`NotificationCategory`: `TRANSACTIONAL`, `MARKETING`], `channel` [`NotificationChannel`: `EMAIL`], `event_type`, `status` [`NotificationStatus`], `idempotency_key` [`uq_notifications_idempotency_key`], `subject`, `summary`, `recipient_hint`, `provider_name`, `attempts`, `last_error`, timestamps)
  - `NotificationDeliveryAttemptModel` (`notification_delivery_attempts`: per-attempt provider dispatch outcome under `DeliveryAttemptStatus`, timestamps, error metadata)
- **Event Coverage (Source of Truth = Committed Domain Transitions)**:
  - **Transactional**: `ORDER_CONFIRMED` (order placed & payment captured), `PAYMENT_ACTION_REQUIRED` (`payment_intent.requires_action` / 3DS action required), picking/substitution/packing updates, `ORDER_DISPATCHED` / out for delivery, delivery completed (`ORDER_DELIVERED`), delivery failed (`DELIVERY_FAILED`), Click & Collect ready/collected (`ORDER_READY_FOR_COLLECTION`, `ORDER_COLLECTED`), `EXPIRY_RACE_AUTO_REFUND`, refund request lifecycle (`REFUND_REQUEST_UNDER_REVIEW`, `REFUND_REQUEST_APPROVED`, `REFUND_REQUEST_CANCELLED`), refund processed, and return lifecycle (`RETURN_REJECTED`, `RETURN_RECEIVED`, `RETURN_CANCELLED`).
  - **Marketing (Explicit Opt-In Required)**: `PROMOTIONAL_OFFER`, `LOYALTY_ANNOUNCEMENT`, `SPECIAL_CAMPAIGN`.
- **APIs**: `GET/PATCH /api/v1/notifications/preferences`, `POST /api/v1/notifications/consent`, `GET /api/v1/notifications/history`, `GET /api/v1/admin/notifications`, `GET /api/v1/admin/notifications/{notification_id}`, `POST /api/v1/admin/notifications/{notification_id}/retry`.
- **Business Rules**:
  - **Strict Transactional vs. Marketing Separation**: Registration defaults `marketing_email_consent = false` unless explicitly opted in (`marketing_opt_in`). Marketing sends are blocked when consent is absent or withdrawn, whereas transactional emails remain enabled (`transactional_email_enabled = true`) and cannot be misused to bypass marketing consent.
  - **3-Phase At-Least-Once Execution & Authorization Cutoff**: `OutboxProcessorService._execute_email_job` locks `customer_profiles` → `customer_notification_preferences` and persists `NotificationModel` intent (`uq_notifications_idempotency_key` + `FOR UPDATE`) in `Tx1`, committing before `EmailDispatcher` network I/O (the dispatch authorization cutoff; DB locks are never held across SES calls). External delivery is **at-least-once** across Tx1/SES/Tx2 (DB crash/write failure after SES acceptance replays until Tx2 commits `SENT`; post-`SENT` replays deduplicate). Consent withdrawals committed before Tx1 cutoff suppress queued sends (`SKIPPED`).
  - **Privacy, Consent Timestamps & GDPR Retention**: Consent timestamps (`marketing_consent_granted_at` / `marketing_consent_withdrawn_at`), `marketing_consent_source`, and `marketing_consent_history` update **only** on real state transitions (`false ↔ true`); legacy opted-in profiles retain `LEGACY_PROFILE` with `NULL` grant time. Customer history omits internal `last_error` and hides secret `pickup_code`; live error sanitization redacts email strings. GDPR anonymization erases `ip_address`/`actor_user_id`/`request_id` on `marketing_consent_history` via the anonymized-only trigger exception while preserving immutable consent evidence, redacts `notifications` (`subject`/`summary = '[REDACTED]'`, `recipient_domain = NULL`, `last_error = NULL`), clears `notification_delivery_attempts.error_message`, and scrubs PII keys from `outbox_jobs.payload`.
  - **RBAC**: Admin monitoring and retry endpoints require `STORE_MANAGER` or `ADMIN`; `PICKER_STAFF` receives `403`.
- **Exclusions**: Browser push runtime infrastructure, SMS/WhatsApp channels, automated campaign segmentation/scheduling builders, and open/click tracking pixels.
- **Dependencies**: `auth`, `customers`, `orders`, `payments`, `delivery`, `collection`, `returns_refunds`, `loyalty`, `audit`.
- **Testing Requirements**: Unit consent/template/idempotency tests, API RBAC & customer isolation tests, PostgreSQL outbox-to-notification & append-only consent history integration tests, Alembic `0012_customer_engagement` migration tests, BFF/UI Vitest tests, and Playwright E2E journeys.

---

### Module 21: Irish Catalogue Enrichment (`catalogue.enrichment`) — Increment 3G.11
- **Responsibilities**: Look up external product metadata (prioritising Open Food Facts and products distributed in Ireland), normalize/validate values, stage field-level diffs (`CatalogueEnrichmentModel` + `CatalogueEnrichmentFieldModel`) without modifying live products, support field-by-field manager review with optimistic concurrency protection, execute SSRF-hardened external image ingestion strictly outside database transactions with storage compensation on DB failure, enforce ODbL vs. image-specific licensing rules, and purge expired raw snapshots via existing `OutboxWorker` maintenance.
- **Entities**:
  - `CatalogueEnrichmentModel` (`catalogue_enrichments`: `id`, `product_id` [nullable FK `products.id`], `idempotency_key`, `provider`, `provider_product_id`, `barcode`, `market_relevance`, `sales_markets_tags`, `source_countries_raw`, `product_origin_tags`, `manufacturing_places_raw`, `database_license`, `database_attribution`, `normalized_payload`, `raw_snapshot`, `raw_snapshot_expires_at`, `raw_snapshot_purged_at`, `status`, `last_error_code`, `last_error_message`, `retry_count`, `retry_claimed_at`, timestamps).
  - `CatalogueEnrichmentFieldModel` (`catalogue_enrichment_fields`: `enrichment_id`, `field_name`, `existing_value`, `proposed_value`, `validation_status`, `validation_errors`, `review_status`, `field_metadata`, `reviewed_by_user_id`, `reviewed_at`, `applied_at`).
  - Additive columns on `products` (`ingredients_text`, `nutrition_info` JSONB, `ix_products_barcode`) and provenance columns on `catalogue_media_assets` (`source_provider`, `source_external_id`, `source_license`, `source_attribution`, `source_url`).
- **Status Transitions & Field Decisions**:
  - **Field (`review_status`)**: `validation_status == VALID` -> starts `PENDING` -> transitions to `APPROVED` (updates `ProductModel`) or `REJECTED` (no mutation). Re-submitting the exact same decision is idempotent; conflicting decisions (`APPROVED <-> REJECTED`) return `409 Conflict`. `INVALID`, `MISSING`, and `UNAVAILABLE` fields start `INVALID` and are unapprovable (`422 ValidationDomainError`).
  - **Parent (`status`)**: `FAILED` (recoverable via atomic `/retry` lease `RETRYING` -> `PENDING`, rejecting concurrent active retries with `409 ENRICHMENT_RETRY_IN_PROGRESS`), `RETRYING` (exclusive retry claim with `retry_claimed_at` stale-lease recovery), `PENDING` (`approved == 0, pending > 0`), `PARTIALLY_APPROVED` (`approved > 0` and `(pending > 0 or rejected > 0)`), `APPROVED` (`all VALID fields APPROVED`), `REJECTED` (`approved == 0, pending == 0`), `SUPERSEDED` (prior open enrichment replaced on `refresh=true` or retry recovery).
- **Business Rules & Safeguards**:
  - **Source of Truth & Customer Isolation**: Internal `products` remains the single source of truth. Staging never mutates live product rows; customer APIs (`/api/v1/products*`) never expose unapproved staged records. Pricing, VAT, DRS deposits, stock, and supplier costs are excluded from enrichment.
  - **Strict Barcode Normalization**: Supports **EAN-8 (8)**, **UPC-A (12)**, and **EAN-13 (13)** consumer barcodes with GS1 Mod-10 checksum verification and leading-zero preservation (`GTIN-14 / ITF-14` rejected with `422`). Canonical UPC-A <-> leading-zero EAN-13 matching detects ambiguous multi-product matches (`409 AMBIGUOUS_BARCODE_MATCH`), product/barcode mismatches (`409 BARCODE_PRODUCT_MISMATCH`), and defaults `allow_unmatched=false` (`404 PRODUCT_NOT_FOUND`).
  - **Irish Relevance vs. Product Origin**: Classifies `IRISH_MARKET`, `UK_AND_COMMON_MARKET`, `NON_IRISH_KNOWN`, and `UNKNOWN` strictly from explicit declared sales countries (`countries_tags`), distinguishing sales market (`sales_markets_tags`) from manufacturing origin (`product_origin_tags`) and **never inferring Ireland from barcode prefixes (`539`)**.
  - **Optimistic Concurrency**: Inside `Tx2` (`FOR UPDATE` on `products` then `catalogue_enrichments`), compares live `ProductModel` field values against each approved field's staged `existing_value`; any divergence aborts the transaction cleanly (`409 STALE_ENRICHMENT_DATA`) and requires refreshing the staging snapshot.
  - **Decoupled Image Ingestion, SSRF & Compensation**: External image ingestion is disabled by default (`CATALOGUE_ENRICHMENT_ALLOW_EXTERNAL_IMAGES=false`) and gated on allowlisted HTTPS hosts, explicit open-license + attribution metadata, DNS private/loopback/link-local IP rejection with TCP IP-pinning (preserving SNI hostname), redirect blocking, size caps, and `validate_and_sniff_image`. Phase 2 downloads and `MediaStorageProvider.put_bytes` execute **strictly outside DB transactions**; `Tx2` failure triggers immediate best-effort storage deletion compensation, complemented by grace-window orphan cleanup in `OutboxWorker`. Before enabling external image ingestion in production, confirm the active object-storage `MediaStorageProvider` implements `list_objects_older_than` (or bucket lifecycle expiration) so rare failed compensations are reliably reaped.
  - **Multi-Instance Rate Limiting & Compact Audits**: Reuses `PostgresSlidingWindowRateLimiter` across replicas. `AuditLogModel` records per-field decisions (`before_value`/`after_value`) without dumping `raw_snapshot` blobs.
- **Dependencies**: `catalogue`, `auth`, `audit`.
- **Testing Requirements**: Unit barcode/relevance/nutrition/provider/SSRF/compensation tests, API RBAC & isolation tests, PostgreSQL constraint/concurrency/retention integration tests, Alembic `0013_catalogue_enrichment` migration tests, BFF/UI Vitest tests, and mocked-OFF Playwright E2E flow.
