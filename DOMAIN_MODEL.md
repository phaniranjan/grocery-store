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
- **Responsibilities**: Store Irish VAT categories, manage product retail prices (VAT-inclusive EUR), compute line-item net, VAT, gross, and optional DRS deposit totals using exact `Decimal` math.
- **Entities**:
  - `TaxCategory` (`id`, `code` [`ZERO`, `SECOND_REDUCED`, `REDUCED`, `STANDARD`], `name`, `rate` [`0.0000`, `0.0900`, `0.1350`, `0.2300`], `is_active`)
  - `ProductPrice` (`id`, `product_id`, `unit_price_incl_vat`, `compare_at_price`, `valid_from`, `valid_to`)
  - `PriceChangeAudit` (`id`, `product_id`, `old_price`, `new_price`, `changed_by_user_id`, `changed_at`)
- **Relationships**: `TaxCategory` 1:N `Product`; `Product` 1:N `ProductPrice`.
- **APIs**: `PUT /admin/products/{id}/price`, `GET /admin/tax-categories`, `PATCH /admin/tax-categories/{id}`.
- **Business Rules**:
  - All prices are stored in `Decimal(12, 2)` EUR, inclusive of VAT (`>= 0`).
  - Backwards VAT extraction formula: `net = (gross / (1 + rate)).quantize(Decimal("0.01"), ROUND_HALF_UP)`, `vat = gross - net`.
  - When an order is placed, unit price, VAT rate, and extracted VAT amounts are **snapshotted** onto `order_items` so later price or tax changes never alter historical receipts.
- **Dependencies**: `catalogue`, `auth` (audit user ID).
- **Testing Requirements**: Exhaustive unit tests for Irish VAT rates (0%, 9%, 13.5%, 23%), rounding edge cases (half-cent rounding), mixed-VAT baskets, and DRS deposit non-taxable/non-discountable math.

---

### Module 6: Inventory Management (`inventory`)
- **Responsibilities**: Maintain real-time stock quantities (`on_hand_qty`, `reserved_qty`), prevent overselling via row-level locks and reservations, log all stock movements, and surface low-stock alerts.
- **Entities**:
  - `InventoryItem` (`product_id`, `on_hand_qty`, `reserved_qty`, `low_stock_threshold`, `version`, `updated_at`)
  - `StockReservation` (`id`, `order_id`, `product_id`, `qty`, `expires_at`, `status` [`ACTIVE`, `COMMITTED`, `RELEASED`, `EXPIRED`])
  - `InventoryMovement` (`id`, `product_id`, `delta_qty`, `reason` [`STOCK_TAKE`, `RESTOCK`, `ORDER_COMMIT`, `ORDER_CANCEL`, `DAMAGE`, `EXPIRY`], `reference_id`, `actor_user_id`, `created_at`)
- **Relationships**: `InventoryItem` 1:1 `Product`; `StockReservation` N:1 `Order`, N:1 `Product`.
- **APIs**: `GET /admin/inventory`, `POST /admin/inventory/{product_id}/adjust`, `POST /admin/inventory/bulk-import`.
- **Business Rules**:
  - `available_qty = on_hand_qty - reserved_qty` must always remain `>= 0` (enforced by DB `CHECK (on_hand_qty >= 0 AND reserved_qty >= 0 AND reserved_qty <= on_hand_qty)`).
  - Multi-product reservations lock `inventory_items` in ascending `product_id` order (`SELECT ... FOR UPDATE`).
  - Expired `ACTIVE` reservations (past 15-minute TTL) are released automatically by the background worker.
- **Dependencies**: `catalogue`.
- **Testing Requirements**: Concurrent PostgreSQL integration tests (`asyncio.gather` simulating 10 simultaneous checkouts for the last 2 units of a product — verifying zero overselling and zero deadlocks).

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
- **Responsibilities**: Orchestrate pre-checkout validation (address/Eircode, slot eligibility, minimum order, promo rules, stock), create atomic stock + slot reservations, calculate authoritative totals, and initialize Stripe PaymentIntents with idempotency.
- **Entities**:
  - `IdempotencyKey` (`id`, `key`, `user_id`, `endpoint`, `request_hash`, `response_status`, `response_body`, `created_at`, `expires_at`)
  - `StoreSettings` (`id`, `min_order_eur`, `delivery_fee_eur`, `free_delivery_threshold_eur`, `collection_fee_eur`, `allowed_eircode_prefixes`, `delivery_vat_mode`)
- **Relationships**: Coordinates across `Cart`, `FulfilmentSlot`, `InventoryItem`, `Order`, `Payment`, and `Promotion`.
- **APIs**: `POST /checkout/preview`, `POST /checkout/confirm`.
- **Business Rules**:
  - `POST /checkout/confirm` requires `Idempotency-Key` header; replaying the same key with the same payload returns the stored response; reusing the key with a different payload returns `422`.
  - Minimum order amount applies to merchandise subtotal (excluding delivery fee & DRS deposits).
  - Entire DB side (order creation, stock reservation, slot increment) runs in one `UnitOfWork` transaction before invoking Stripe. If Stripe API call fails, the reservation is rolled back/released cleanly.
- **Dependencies**: `cart`, `customers`, `slots`, `inventory`, `pricing_vat`, `promotions`, `orders`, `payments`.
- **Testing Requirements**: Integration tests for idempotency replay/conflict, minimum order rejection, slot full rejection, and Stripe failure rollback.

---

### Module 9: Orders (`orders`)
- **Responsibilities**: Manage the authoritative order aggregate, line-item snapshots, auditable status transitions, customer cancellation before cutoff, picking & substitution recording, and variable-weight reconciliation.
- **Entities**:
  - `Order` (`id`, `order_number`, `customer_id`, `fulfilment_type` [`DELIVERY`, `COLLECTION`], `slot_id`, `status`, `subtotal_incl_vat`, `discount_amount`, `delivery_fee_incl_vat`, `deposit_total`, `vat_total`, `total_amount`, `promo_code`, `notes`, `version`, `created_at`)
  - `OrderItem` (`id`, `order_id`, `product_id`, `product_name_snapshot`, `sku_snapshot`, `pricing_unit`, `ordered_qty`, `picked_qty`, `ordered_weight_grams`, `actual_weight_grams`, `unit_price_incl_vat`, `vat_rate`, `vat_amount`, `deposit_amount`, `line_total`, `pick_status` [`PENDING`, `PICKED`, `SUBSTITUTED`, `OUT_OF_STOCK`])
  - `SubstitutionRecord` (`id`, `order_item_id`, `original_product_id`, `substitute_product_id`, `substitute_name_snapshot`, `original_unit_price`, `substitute_unit_price`, `price_difference_refunded`, `picker_user_id`, `created_at`)
  - `OrderStatusHistory` (`id`, `order_id`, `from_status`, `to_status`, `changed_by_user_id`, `reason`, `created_at`)
- **Relationships**: `Order` 1:N `OrderItem`, 1:N `OrderStatusHistory`, 1:1 `DeliveryFulfilment` or `CollectionFulfilment`.
- **APIs**: `GET /orders`, `GET /orders/{id}`, `POST /orders/{id}/cancel`, `GET /admin/orders`, `PATCH /admin/orders/{id}/status`, `POST /admin/orders/{id}/items/{item_id}/pick`, `POST /admin/orders/{id}/items/{item_id}/substitute`.
- **Business Rules**:
  - Strict finite state machine: invalid transitions raise `InvalidOrderStateTransitionError`.
  - Self-service cancellation permitted only when `status == CONFIRMED` and `now() < slot.cutoff_at`.
  - Picking reconciliation: if item is `OUT_OF_STOCK` (and `REFUND` preference) or weighed lower than estimated or substituted with a cheaper item, automatically trigger partial refund calculation upon `PACKED` completion.
- **Dependencies**: `inventory`, `payments`, `slots`, `notifications`.
- **Testing Requirements**: State machine transition matrix tests, partial refund math tests on out-of-stock/underweight items, cancellation cutoff tests.

---

### Module 10: Payments and Refunds (`payments`)
- **Responsibilities**: Abstract Stripe PaymentIntent creation, manual/auto capture settlement, full and partial refunds, idempotent webhook signature verification, and webhook event deduplication.
- **Entities**:
  - `Payment` (`id`, `order_id`, `stripe_payment_intent_id`, `status` [`REQUIRES_PAYMENT`, `AUTHORIZED`, `SUCCEEDED`, `FAILED`, `CANCELLED`, `PARTIALLY_REFUNDED`, `REFUNDED`], `amount_authorized`, `amount_captured`, `amount_refunded`, `currency`, `created_at`)
  - `Refund` (`id`, `payment_id`, `order_id`, `stripe_refund_id`, `amount`, `reason`, `status` [`PENDING`, `SUCCEEDED`, `FAILED`], `initiated_by_user_id`, `created_at`)
  - `WebhookEvent` (`id`, `stripe_event_id`, `event_type`, `processed_at`, `payload_hash`)
- **Relationships**: `Payment` N:1 `Order`; `Payment` 1:N `Refund`.
- **APIs**: `POST /webhooks/stripe`, `POST /admin/orders/{id}/refunds`, `GET /admin/payments`.
- **Business Rules**:
  - Raw request body + `Stripe-Signature` must pass `stripe.Webhook.construct_event` before any DB update.
  - `webhook_events.stripe_event_id` unique constraint ensures at-most-once state processing even when Stripe retries webhooks.
  - `SUM(refund.amount) <= payment.amount_captured` enforced in service logic and DB check.
- **Dependencies**: `orders`, `inventory` (on payment confirmation/failure), `notifications`.
- **Testing Requirements**: Mocked Stripe gateway + real signature verification tests (valid, expired, tampered signature), duplicate webhook idempotency tests, partial refund boundary tests.

---

### Module 11: Home Delivery (`delivery`)
- **Responsibilities**: Store delivery destination snapshots, validate Eircode serviceability, manage dispatch manifests, and track home delivery lifecycle (`PENDING_DISPATCH` → `OUT_FOR_DELIVERY` → `DELIVERED` / `FAILED_ATTEMPT`).
- **Entities**:
  - `DeliveryFulfilment` (`id`, `order_id`, `recipient_name`, `phone`, `address_line_1`, `address_line_2`, `city`, `county`, `eircode`, `delivery_notes`, `driver_name`, `status`, `dispatched_at`, `delivered_at`)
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
- **Responsibilities**: Reliable asynchronous dispatch of push notifications (FCM) and transactional emails (SES) via a PostgreSQL-backed outbox queue, plus FCM device token management.
- **Entities**:
  - `DeviceToken` (`id`, `user_id`, `platform` [`ANDROID`, `IOS`], `fcm_token`, `is_active`, `last_seen_at`)
  - `OutboxJob` (`id`, `job_type` [`SEND_EMAIL`, `SEND_PUSH`, `RELEASE_EXPIRED_HOLD`], `payload`, `status` [`PENDING`, `PROCESSING`, `SENT`, `FAILED`], `attempts`, `next_retry_at`, `last_error`, `created_at`)
- **Relationships**: `DeviceToken` N:1 `User`.
- **APIs**: `POST /notifications/devices`, `DELETE /notifications/devices/{token}`.
- **Business Rules**:
  - Outbox jobs are inserted **inside the same database transaction** as order confirmation/status change so notifications are never lost or sent for rolled-back transactions.
  - Invalid/unregistered FCM tokens returned by Firebase are automatically deactivated.
  - Exponential backoff retry up to 5 attempts before marking `FAILED`.
- **Dependencies**: `auth`.
- **Testing Requirements**: Unit tests with mocked FCM/SES adapters; worker retry & `SKIP LOCKED` concurrency tests.

---

### Module 15: Promotions and Discounts (`promotions`)
- **Responsibilities**: Manage promotional discount codes, validate eligibility rules (date range, minimum spend, usage limits per user and globally), and calculate deterministic discount allocations across mixed-VAT baskets.
- **Entities**:
  - `Promotion` (`id`, `code`, `discount_type` [`PERCENTAGE`, `FIXED_AMOUNT`], `discount_value`, `min_order_eur`, `max_discount_eur`, `max_total_uses`, `max_uses_per_customer`, `current_uses`, `starts_at`, `ends_at`, `is_active`)
  - `PromotionRedemption` (`id`, `promotion_id`, `customer_id`, `order_id`, `discount_applied_eur`, `created_at`)
- **Relationships**: `Promotion` 1:N `PromotionRedemption`; `Promotion` 1:N `Order`.
- **APIs**: `POST /promotions/validate`, `GET/POST/PATCH /admin/promotions`.
- **Business Rules**:
  - Promo codes are case-insensitive (normalized uppercase).
  - Discounts apply to eligible merchandise subtotal **only** — never to DRS deposits or delivery fees.
  - In mixed-VAT baskets, discount is apportioned proportionally across line items by gross value so Irish VAT reporting stays accurate.
- **Dependencies**: `customers`, `orders`.
- **Testing Requirements**: Unit tests for percentage cap, minimum spend, expiry, per-customer redemption limit, and proportional VAT apportionment.

---

### Module 16: Administration and Reporting (`admin_reporting`)
- **Responsibilities**: Expose operational dashboards, picking/dispatch queues, VAT & revenue summaries (CSV export for Irish accounting), low-stock reports, and immutable admin audit logs.
- **Entities**:
  - `AuditLog` (`id`, `actor_user_id`, `action`, `entity_type`, `entity_id`, `metadata_json`, `ip_address`, `created_at`)
- **Relationships**: `AuditLog` N:1 `User`.
- **APIs**: `GET /admin/reports/daily-sales`, `GET /admin/reports/vat-summary?from=...&to=...&format=csv`, `GET /admin/reports/low-stock`, `GET /admin/audit-logs`, `GET/PATCH /admin/settings`.
- **Business Rules**:
  - Reports read strictly from confirmed/completed orders and refund records.
  - VAT report groups net sales and VAT collected by Irish VAT rate (`0%`, `9%`, `13.5%`, `23%`) minus refunded VAT.
  - All admin write actions (price updates, stock adjustments, refunds, slot overrides, promo creation) write an `AuditLog` row in the same transaction.
- **Dependencies**: `orders`, `payments`, `inventory`, `pricing_vat`, `auth`.
- **Testing Requirements**: Integration tests verifying VAT summary CSV totals reconcile exactly to sum of `order_items` minus `refunds`.
