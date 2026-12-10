# API Design — Grocery Commerce Platform (`/api/v1`)

## 1. API Standards & Conventions

- **Protocol**: REST over HTTPS (JSON payloads, UTF-8).
- **Base Path**: `/api/v1` (Health probes at `/health/live`, `/health/ready`).
- **Schema Generation**: FastAPI OpenAPI 3.1 specification exported at `/openapi.json` (disabled in production or restricted if desired, enabled in CI to auto-generate TypeScript & Dart clients).
- **Monetary Representation**: JSON string formatted to 2 decimal places (`"12.50"`) or strict decimal strings/numbers parsed into `Decimal` on backend and `Decimal`/minor units on clients—recommended: **stringified EUR decimals** (e.g., `"total_amount": "42.95"`) to prevent IEEE-754 float precision loss in JavaScript/Dart JSON parsers.
- **Pagination**: Offset/limit (`?limit=24&offset=0`, max `limit=100`) returning `{ "items": [...], "total": 142, "limit": 24, "offset": 0 }`.
- **Idempotency**: Required via `Idempotency-Key: <uuid>` header on `POST /checkout/confirm` and `POST /admin/orders/{id}/refunds`.
- **Standard Error Envelope**:
```json
{
  "error": {
    "code": "INSUFFICIENT_STOCK",
    "message": "Only 2 units of Kerrygold Butter 250g remain in stock.",
    "details": [{"product_id": "...", "available_qty": "2.000"}],
    "request_id": "req_01J..."
  }
}
```

---

## 2. Role-Based Access Control (RBAC) Matrix

| Role | Access Scope |
| :--- | :--- |
| **Anonymous** | Health checks, Auth endpoints, Public Catalogue/Categories, Public Slots preview, Stripe Webhook (signature-verified). |
| **`CUSTOMER`** | Own profile & addresses, Cart, Promo validation, Checkout, Own orders (view/cancel), Device token registration. |
| **`PICKER_STAFF`** | All `CUSTOMER` endpoints (if also shopping) + Admin Orders queue, Pick/Weigh/Substitute items, Collection staging/handover, Delivery manifest view. |
| **`STORE_MANAGER`** | All `PICKER_STAFF` endpoints + Catalogue/Categories/Pricing CRUD, Inventory adjustments, Slots CRUD, Promotions CRUD, Refunds, Operational Reports. |
| **`ADMIN`** | Full access including Store Settings, Tax Category management, Staff user role management, and Audit Logs. |

---

## 3. Complete API Endpoint Inventory

### 3.1 System, Health & Metrics
| Method | Path | Auth | Purpose |
| :--- | :--- | :--- | :--- |
| `GET` | `/health/live` | Public | Process liveness probe independent of DB/external dependencies |
| `GET` | `/health/ready` | Public | Readiness probe verifying PostgreSQL connectivity (short timeout) and critical storage/config state |
| `GET` | `/health/workers` | Public (sanitized) | Worker heartbeat freshness and stall probe (`503` when no active workers or any worker stale/failing; no raw errors/secrets) |
| `GET` | `/metrics` | `METRICS_AUTH_TOKEN` in staging/prod | Prometheus text-format HTTP metrics + live cross-process PostgreSQL outbox/worker metrics |

### 3.2 Authentication (`auth`)
| Method | Path | Auth | Purpose |
| :--- | :--- | :--- | :--- |
| `POST` | `/api/v1/auth/register` | Public | Register customer account + create profile |
| `POST` | `/api/v1/auth/login` | Public | Authenticate & issue JWT access + refresh token |
| `POST` | `/api/v1/auth/refresh` | Public | Rotate refresh token & issue new access token |
| `POST` | `/api/v1/auth/logout` | Authenticated | Revoke current refresh token family |
| `POST` | `/api/v1/auth/password-reset/request` | Public | Enqueue password reset email |
| `POST` | `/api/v1/auth/password-reset/confirm` | Public | Verify reset token & update password |
| `GET` | `/api/v1/auth/me` | Authenticated | Get current user identity & role |

### 3.3 Customers (`customers`)
| Method | Path | Auth | Purpose |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/customers/me` | `CUSTOMER` | Fetch profile & substitution preference |
| `PATCH` | `/api/v1/customers/me` | `CUSTOMER` | Update name, phone, default substitution pref |
| `DELETE` | `/api/v1/customers/me` | `CUSTOMER` | GDPR account deletion & PII anonymization |
| `GET` | `/api/v1/customers/me/addresses` | `CUSTOMER` | List saved delivery addresses |
| `POST` | `/api/v1/customers/me/addresses` | `CUSTOMER` | Add Eircode-validated address |
| `PATCH` | `/api/v1/customers/me/addresses/{address_id}` | `CUSTOMER` | Edit address or set default |
| `DELETE` | `/api/v1/customers/me/addresses/{address_id}` | `CUSTOMER` | Remove saved address |

### 3.4 Catalogue & Categories (`catalogue`, `categories`)
| Method | Path | Auth | Purpose |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/categories` | Public | Nested 2-level category tree |
| `GET` | `/api/v1/products` | Public | Search & filter (`q`, `category_id`, `dietary`, `in_stock_only`, `sort`, `limit`, `offset`) |
| `GET` | `/api/v1/products/{product_id}` | Public | Product details, allergens, VAT badge, live availability |
| `POST` | `/api/v1/admin/categories` | `STORE_MANAGER`+ | Create category |
| `PATCH` | `/api/v1/admin/categories/{category_id}` | `STORE_MANAGER`+ | Update category / sort order |
| `DELETE` | `/api/v1/admin/categories/{category_id}` | `STORE_MANAGER`+ | Deactivate/delete empty category |
| `POST` | `/api/v1/admin/products` | `STORE_MANAGER`+ | Create product + initial inventory record |
| `PATCH` | `/api/v1/admin/products/{product_id}` | `STORE_MANAGER`+ | Update product metadata / active status |
| `PUT` | `/api/v1/admin/products/{product_id}/price` | `STORE_MANAGER`+ | Update price/VAT category (writes audit record) |
| `POST` | `/api/v1/admin/products/{product_id}/image-upload-url` | `STORE_MANAGER`+ | Generate S3 presigned upload URL |

### 3.5 Inventory (`inventory`)
| Method | Path | Auth | Purpose |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/admin/inventory` | `PICKER_STAFF`+ | List stock levels, reserved counts, low-stock flags |
| `POST` | `/api/v1/admin/inventory/{product_id}/adjust` | `STORE_MANAGER`+ | Manual stock adjustment with reason code |
| `POST` | `/api/v1/admin/inventory/bulk-import` | `STORE_MANAGER`+ | Bulk CSV stock-take import |
| `GET` | `/api/v1/admin/inventory/{product_id}/movements` | `STORE_MANAGER`+ | View stock movement ledger |

### 3.6 Cart & Promotions (`cart`, `promotions`)
| Method | Path | Auth | Purpose |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/cart` | `CUSTOMER` | Get hydrated cart with live prices, VAT, DRS deposit, stock flags |
| `POST` | `/api/v1/cart/items` | `CUSTOMER` | Add/increment item in cart |
| `PATCH` | `/api/v1/cart/items/{product_id}` | `CUSTOMER` | Set item quantity or substitution preference |
| `DELETE` | `/api/v1/cart/items/{product_id}` | `CUSTOMER` | Remove item from cart |
| `POST` | `/api/v1/cart/merge` | `CUSTOMER` | Merge guest local cart items upon login |
| `POST` | `/api/v1/cart/promo` | `CUSTOMER` | Apply & validate promo code on cart |
| `DELETE` | `/api/v1/cart/promo` | `CUSTOMER` | Remove promo code from cart |
| `GET` | `/api/v1/promotions/active` | Public / Optional `CUSTOMER` | List live active promotions (with per-customer remaining uses when signed in) |
| `POST` | `/api/v1/promotions/validate` | `CUSTOMER` | Validate promo code and preview largest-remainder cart allocation |
| `GET` | `/api/v1/admin/promotions` | `STORE_MANAGER`+ | List promotions (`is_active`, `status`, `code`, `limit`, `offset`) |
| `POST` | `/api/v1/admin/promotions` | `STORE_MANAGER`+ | Create promo code |
| `GET` | `/api/v1/admin/promotions/{promotion_id}` | `STORE_MANAGER`+ | Inspect single promotion and cumulative discount totals |
| `PATCH` | `/api/v1/admin/promotions/{promotion_id}` | `STORE_MANAGER`+ | Enable/disable or update promo rules (`max_total_uses >= current_uses`) |
| `GET` | `/api/v1/admin/promotions/{promotion_id}/redemptions` | `STORE_MANAGER`+ | Paginated redemption ledger joined with order & customer summary |

### 3.7 Fulfilment Slots (`slots`)
| Method | Path | Auth | Purpose |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/slots` | Public | Query open slots (`type=DELIVERY\|COLLECTION`, `from`, `to`) |
| `POST` | `/api/v1/admin/slots/generate` | `STORE_MANAGER`+ | Generate slots for next N days from templates |
| `POST` | `/api/v1/admin/slots` | `STORE_MANAGER`+ | Create ad-hoc slot |
| `PATCH` | `/api/v1/admin/slots/{slot_id}` | `STORE_MANAGER`+ | Update `max_orders` or `is_blocked` |

### 3.8 Checkout & Customer Orders (`checkout`, `orders`)
| Method | Path | Auth | Purpose |
| :--- | :--- | :--- | :--- |
| `POST` | `/api/v1/checkout/preview` | `CUSTOMER` | Validate `tax_config_confirmed`, cart, address Eircode, slot, delivery fee, VAT & totals |
| `POST` | `/api/v1/checkout/confirm` | `CUSTOMER` | **Idempotent**: reserve stock & slot (`Order -> Slot -> Inventory ASC -> Reservations`), create Order + PaymentIntent (`503 PAYMENT_STATUS_UNCERTAIN` preserves holds on timeout) |
| `GET` | `/api/v1/orders` | `CUSTOMER` | Paginated customer order history |
| `GET` | `/api/v1/orders/{order_id}` | `CUSTOMER` | Full order detail, line-item VAT breakdown, substitutions, status history |
| `POST` | `/api/v1/orders/{order_id}/cancel` | `CUSTOMER` | Self-service cancel before picking/cutoff (releases holds under global lock order & triggers refund) |

### 3.9 Store Operations: Picking, Delivery, Collection & Refunds (`orders`, `delivery`, `collection`, `payments`)
| Method | Path | Auth | Purpose |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/admin/orders` | `PICKER_STAFF`+ | Filter orders by status, slot, fulfilment type |
| `GET` | `/api/v1/admin/orders/{order_id}` | `PICKER_STAFF`+ | Full operational order detail |
| `PATCH` | `/api/v1/admin/orders/{order_id}/status` | `PICKER_STAFF`+ | Advance order status (`PICKING`, `PACKED`, etc.) |
| `POST` | `/api/v1/admin/orders/{order_id}/items/{item_id}/pick` | `PICKER_STAFF`+ | Record picked qty / actual weight (grams) / out-of-stock |
| `POST` | `/api/v1/admin/orders/{order_id}/items/{item_id}/substitute` | `PICKER_STAFF`+ | Record substitute product & price delta |
| `GET` | `/api/v1/admin/deliveries/manifest` | `PICKER_STAFF`+ | Delivery route manifest for a slot |
| `PATCH` | `/api/v1/admin/deliveries/{order_id}/dispatch` | `PICKER_STAFF`+ | Mark order out for delivery |
| `PATCH` | `/api/v1/admin/deliveries/{order_id}/complete` | `PICKER_STAFF`+ | Mark delivered (or failed attempt) |
| `GET` | `/api/v1/admin/collections` | `PICKER_STAFF`+ | List Click & Collect orders by slot |
| `PATCH` | `/api/v1/admin/collections/{order_id}/ready` | `PICKER_STAFF`+ | Set staging zone & notify customer ready for pickup |
| `POST` | `/api/v1/admin/collections/{order_id}/collect` | `PICKER_STAFF`+ | Verify `pickup_code` & complete handover |
| `POST` | `/api/v1/admin/orders/{order_id}/refunds` | `STORE_MANAGER`+ | **Idempotent**: issue full or partial Stripe refund |

### 3.10 Payments Webhook, Notifications & Admin Reporting (`payments`, `notifications`, `admin_reporting`)
| Method | Path | Auth | Purpose |
| :--- | :--- | :--- | :--- |
| `POST` | `/api/v1/webhooks/stripe` | Stripe Signed | Verify `Stripe-Signature` & process `payment_intent.*`, `charge.refunded` |
| `POST` | `/api/v1/notifications/devices` | Authenticated | Register/refresh FCM device token |
| `DELETE` | `/api/v1/notifications/devices/{token}` | Authenticated | Deregister FCM token on logout |
| `GET` | `/api/v1/admin/tax-categories` | `STORE_MANAGER`+ | List Irish VAT categories |
| `PATCH` | `/api/v1/admin/tax-categories/{id}` | `ADMIN` | Update VAT category metadata/rate |
| `GET` | `/api/v1/admin/settings` | `STORE_MANAGER`+ | Get delivery fees, min order, allowed Eircodes |
| `PATCH` | `/api/v1/admin/settings` | `ADMIN` | Update store commercial settings |
| `GET` | `/api/v1/admin/reports/daily-sales` | `STORE_MANAGER`+ | Daily order count, gross, discounts, refunds, net |
| `GET` | `/api/v1/admin/reports/vat-summary` | `STORE_MANAGER`+ | Irish VAT breakdown report (`format=json\|csv`) |
| `GET` | `/api/v1/admin/reports/reconciliation` | `STORE_MANAGER`+ | List Stripe vs. ledger `reconciliation_runs` & mismatches |
| `GET` | `/api/v1/admin/reports/low-stock` | `STORE_MANAGER`+ | Products at or below `low_stock_threshold` |
| `GET` | `/api/v1/admin/audit-logs` | `ADMIN` | Query immutable admin audit logs |
| `POST` | `/api/v1/admin/users` | `ADMIN` | Create/manage staff accounts (`PICKER_STAFF`, `STORE_MANAGER`) |

### 3.11 Purchasing, Suppliers & Goods Receiving (`purchasing`) — Increment 3G.5
| Method | Path | Auth | Purpose |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/admin/suppliers` | `STORE_MANAGER`+ | List/search suppliers and active status |
| `POST` | `/api/v1/admin/suppliers` | `STORE_MANAGER`+ | Create supplier |
| `GET` | `/api/v1/admin/suppliers/{supplier_id}` | `STORE_MANAGER`+ | Get supplier details with sourced products |
| `PATCH` | `/api/v1/admin/suppliers/{supplier_id}` | `STORE_MANAGER`+ | Update supplier details or active status |
| `PUT` | `/api/v1/admin/suppliers/{supplier_id}/products` | `STORE_MANAGER`+ | Upsert supplier-product sourcing terms (`unit_cost_excl_vat`, MOQ, preferred) |
| `DELETE` | `/api/v1/admin/suppliers/{supplier_id}/products/{product_id}` | `STORE_MANAGER`+ | Remove product mapping from supplier |
| `GET` | `/api/v1/admin/purchase-orders` | `STORE_MANAGER`+ | List/filter purchase orders (`status`, `supplier_id`, `q`) |
| `POST` | `/api/v1/admin/purchase-orders` | `STORE_MANAGER`+ | Create `DRAFT` purchase order with cost snapshots |
| `POST` | `/api/v1/admin/purchase-orders/from-low-stock` | `STORE_MANAGER`+ | Generate `DRAFT` purchase order from selected low-stock items (`shortfall_qty`) |
| `GET` | `/api/v1/admin/purchase-orders/{po_id}` | `STORE_MANAGER`+ | View full PO lines, quantities, cost snapshots, and goods receipt history |
| `PATCH` | `/api/v1/admin/purchase-orders/{po_id}` | `STORE_MANAGER`+ | Update `DRAFT` PO header or line items |
| `POST` | `/api/v1/admin/purchase-orders/{po_id}/submit` | `STORE_MANAGER`+ | Explicitly submit `DRAFT` PO to supplier (`SUBMITTED`) |
| `POST` | `/api/v1/admin/purchase-orders/{po_id}/cancel` | `STORE_MANAGER`+ | Cancel `DRAFT` or unreceived `SUBMITTED` PO with reason |
| `POST` | `/api/v1/admin/purchase-orders/{po_id}/receive` | `STORE_MANAGER`+ | **Idempotent** (`Idempotency-Key`): record accepted/damaged/rejected quantities; accepted adds `RESTOCK` inventory |
| `POST` | `/api/v1/admin/purchase-orders/{po_id}/close-short` | `STORE_MANAGER`+ | Explicitly close remaining `outstanding_qty` (`PARTIALLY_RECEIVED` → `RECEIVED`) with reason |

### 3.12 Refunds & Returns (`returns_refunds`) — Increment 3G.7

> `OrderDetailResponse` (`GET /orders/{id}` and `GET /admin/orders/{id}`) remains unchanged; refund requests and physical returns use the dedicated endpoints below.

| Method | Path | Auth | Purpose |
| :--- | :--- | :--- | :--- |
| `POST` | `/api/v1/orders/{order_id}/refund-requests` | `CUSTOMER` (owner) | Submit a refund claim (with optional item lines / optional `return_id`) on a delivered/collected order |
| `GET` | `/api/v1/orders/{order_id}/refund-requests` | `CUSTOMER` (owner) | List customer's refund requests for an order (IDOR-safe) |
| `POST` | `/api/v1/refund-requests/{request_id}/cancel` | `CUSTOMER` (owner) | Cancel own `REQUESTED` refund request |
| `POST` | `/api/v1/orders/{order_id}/returns` | `CUSTOMER` (owner) | Request physical return authorization (`IN_STORE_DROP_OFF` \| `DRIVER_PICKUP`) |
| `GET` | `/api/v1/orders/{order_id}/returns` | `CUSTOMER` (owner) | List customer's physical return requests for an order |
| `POST` | `/api/v1/returns/{return_id}/cancel` | `CUSTOMER` (owner) | Cancel own `REQUESTED` or `AUTHORIZED` return before receipt |
| `GET` | `/api/v1/admin/refunds` | `STORE_MANAGER`+ | List Stripe `refunds` ledger entries with order and payment metadata (`status`, `order_id`, `q`) |
| `GET` | `/api/v1/admin/refund-requests` | `STORE_MANAGER`+ | List/filter customer refund requests (`status`, `requires_return`, `order_id`, `q`) |
| `GET` | `/api/v1/admin/refund-requests/{request_id}` | `STORE_MANAGER`+ | Inspect refund request detail, item breakdown, linked return, and linked Stripe refund |
| `POST` | `/api/v1/admin/refund-requests/{request_id}/review` | `STORE_MANAGER`+ | Transition `REQUESTED` → `UNDER_REVIEW` and optionally enforce `requires_return` |
| `POST` | `/api/v1/admin/refund-requests/{request_id}/approve` | `STORE_MANAGER`+ | **Idempotent** (`Idempotency-Key`): approve refund (`approved_amount`) and execute recoverable Stripe `RefundModel` |
| `POST` | `/api/v1/admin/refund-requests/{request_id}/retry-refund` | `STORE_MANAGER`+ | **Idempotent** (`Idempotency-Key`): retry/reconcile Stripe payout for an `APPROVED` request whose refund is `PENDING` or `FAILED` |
| `POST` | `/api/v1/admin/refund-requests/{request_id}/reject` | `STORE_MANAGER`+ | Reject refund request (`REQUESTED` \| `UNDER_REVIEW` → `REJECTED`) with resolution note |
| `GET` | `/api/v1/admin/returns` | `STORE_MANAGER`+ | List/filter physical return requests (`status`, `order_id`, `q`) |
| `GET` | `/api/v1/admin/returns/{return_id}` | `STORE_MANAGER`+ | Inspect return detail, line quantities, inspection outcomes, and linked refund request |
| `POST` | `/api/v1/admin/orders/{order_id}/returns` | `STORE_MANAGER`+ | Manager-logged return (creates `AUTHORIZED` or immediate `RECEIVED` return) |
| `POST` | `/api/v1/admin/returns/{return_id}/authorize` | `STORE_MANAGER`+ | Authorize customer return (`REQUESTED` → `AUTHORIZED`) |
| `POST` | `/api/v1/admin/returns/{return_id}/reject` | `STORE_MANAGER`+ | Reject return (`REQUESTED` → `REJECTED`) without moving inventory |
| `POST` | `/api/v1/admin/returns/{return_id}/receive` | `STORE_MANAGER`+ | **Idempotent** (`Idempotency-Key`): record physically received quantities (`AUTHORIZED` \| `REQUESTED` → `RECEIVED`) |
| `POST` | `/api/v1/admin/returns/{return_id}/inspect` | `STORE_MANAGER`+ | **Idempotent** (`Idempotency-Key`): classify `received_qty` into `restockable_qty`, `damaged_qty`, `disposed_qty`; only `restockable_qty` appends `RETURN_RESTOCK` inventory movement |

### 3.13 Customer Loyalty & Rewards (`loyalty`) — Increment 3G.9

| Method | Path | Auth | Purpose |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/loyalty/account` | `CUSTOMER` | Get customer's loyalty balance, redeemable balance/EUR estimate, lifetime totals, and active store loyalty rules |
| `GET` | `/api/v1/loyalty/transactions` | `CUSTOMER` | Paginated immutable ledger of the authenticated customer's loyalty transactions (`limit`, `offset`, `transaction_type`) |
| `POST` | `/api/v1/checkout/preview` | `CUSTOMER` | Includes optional `loyalty_points_to_redeem`, validating balance/rules and returning `loyalty_discount_amount`, `estimated_points_earned`, and separate discount totals |
| `POST` | `/api/v1/checkout/confirm` | `CUSTOMER` | Locks `loyalty_accounts FOR UPDATE` in `Tx1`, records `REDEEM` debit, and persists separate `loyalty_points_redeemed` / `loyalty_discount_amount` on the order |
| `GET` | `/api/v1/admin/loyalty/config` | `STORE_MANAGER`+ | Inspect configurable earn rate, redeem rate, minimum redemption threshold, and max merchandise percentage |
| `PATCH` | `/api/v1/admin/loyalty/config` | `STORE_MANAGER`+ | Update loyalty program rules and record an `AuditLog` entry |
| `GET` | `/api/v1/admin/loyalty/customers` | `STORE_MANAGER`+ | Search/list customer loyalty accounts and balances (`q`, `limit`, `offset`) |
| `GET` | `/api/v1/admin/loyalty/customers/{customer_id}` | `STORE_MANAGER`+ | Inspect a customer's loyalty balance and paginated transaction history |
| `POST` | `/api/v1/admin/loyalty/customers/{customer_id}/adjustments` | `STORE_MANAGER`+ | **Idempotent** (`Idempotency-Key`): issue audited manual point credit or debit with mandatory reason (`ADMIN_ADJUSTMENT`) |

### 3.14 Customer Engagement & Notifications (`notifications`) — Increment 3G.10

| Method | Path | Auth | Purpose |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/notifications/preferences` | `CUSTOMER` | Retrieve customer's transactional/marketing email preferences, consent timestamps, consent source, and future push placeholder (`push_notifications_supported: false`) |
| `PATCH` | `/api/v1/notifications/preferences` | `CUSTOMER` | Update customer notification preferences; marketing consent changes append `marketing_consent_history` and `MARKETING_CONSENT_UPDATED` audit log entries |
| `POST` | `/api/v1/notifications/consent` | `CUSTOMER` | Grant or withdraw explicit marketing email consent with source attribution while leaving transactional notifications active |
| `GET` | `/api/v1/notifications/history` | `CUSTOMER` | Paginated history of the authenticated customer's notifications (`category`, `status`, masked `recipient_hint`, order reference, customer-safe summary omitting internal `last_error`) |
| `GET` | `/api/v1/admin/notifications` | `STORE_MANAGER`+ | Operational view of notification records filtered by category, status, event type, or query (`PICKER_STAFF` receives `403`) |
| `GET` | `/api/v1/admin/notifications/{notification_id}` | `STORE_MANAGER`+ | Inspect detailed notification delivery state, `last_error`, outbox job status, and `notification_delivery_attempts` timeline |
| `POST` | `/api/v1/admin/notifications/{notification_id}/retry` | `STORE_MANAGER`+ | Safely re-queue a failed/dead-lettered notification through `outbox_jobs` (`PENDING`), re-checking marketing consent before send |

### 3.15 Irish Catalogue Enrichment (`catalogue.enrichment`) — Increment 3G.11

Customer-facing `GET /api/v1/products` and `GET /api/v1/products/{product_id}` optionally expose `ingredients_text` and `nutrition_info` only after explicit manager approval promotes values onto `products`; unapproved staged records never leak to customers.

| Method | Path | Auth | Purpose |
| :--- | :--- | :--- | :--- |
| `POST` | `/api/v1/admin/catalogue/enrichments` | `STORE_MANAGER`+ | **Idempotent** (`Idempotency-Key`): resolve product/barcode (`EAN-8`/`UPC-A`/`EAN-13`), fetch external provider metadata outside DB Tx, and stage field-level proposals (`PENDING` or `FAILED` on upstream outage; `404` on unmatched barcode) |
| `GET` | `/api/v1/admin/catalogue/enrichments` | `STORE_MANAGER`+ | Paginated review queue filtered by `status`, `provider`, `market_relevance`, `product_id`, or `search` (`PICKER_STAFF` receives `403`) |
| `GET` | `/api/v1/admin/catalogue/enrichments/{enrichment_id}` | `STORE_MANAGER`+ | Retrieve enrichment detail, market/origin metadata, attribution, and field-level differences without exposing raw snapshots |
| `POST` | `/api/v1/admin/catalogue/enrichments/{enrichment_id}/review` | `STORE_MANAGER`+ | Approve or reject selected fields transactionally with optimistic concurrency (`409 STALE_ENRICHMENT_DATA`), decoupled SSRF-checked image ingestion, and `AuditLog` capture |
| `POST` | `/api/v1/admin/catalogue/enrichments/{enrichment_id}/reject` | `STORE_MANAGER`+ | Reject all remaining `PENDING` fields on an enrichment without modifying internal catalogue data |
| `POST` | `/api/v1/admin/catalogue/enrichments/{enrichment_id}/retry` | `STORE_MANAGER`+ | Re-fetch a `FAILED` external provider lookup and transition to `PENDING` on recovery |

### 3.16 Operations & Observability (`ops`) — Increment 3G.12.2

| Method | Path | Auth | Purpose |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/admin/ops/workers` | `STORE_MANAGER`+ | Read-only view of PostgreSQL worker heartbeats, progress timestamps, failure counts, and stale reasons (`HEARTBEAT_EXPIRED`, `PROGRESS_STALLED`, `REPEATED_FAILURES`); `PICKER_STAFF` receives `403` |
| `GET` | `/api/v1/admin/ops/outbox` | `STORE_MANAGER`+ | Read-only view of outbox queue counts (`pending`, `processing`, `sent`, `dead_letter`, `stuck_processing`), `oldest_pending_age_seconds`, `last_success_at`, aggregate worker retry/failure counts, and sanitized recent `DEAD_LETTER` summaries |
