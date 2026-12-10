# Database Design — PostgreSQL 16 Schema Proposal

## 1. Database Standards & Conventions

- **Engine**: PostgreSQL 16 with extensions `pgcrypto` (`gen_random_uuid()`) and `pg_trgm` (typo-tolerant product search).
- **Primary Keys**: `UUID` across public-facing entities to prevent sequential enumeration.
- **Timestamps**: `TIMESTAMPTZ` in UTC (`DEFAULT now()`).
- **Monetary & Decimal Precision**:
  - EUR amounts: `NUMERIC(12, 2)` — never `FLOAT` or `DOUBLE PRECISION`.
  - Tax rates: `NUMERIC(5, 4)` (e.g., `0.2300` stored configurably in `tax_categories`).
  - Quantities & Weights: `NUMERIC(10, 3)`.
- **Foreign Keys**: Explicit `ON DELETE` rules (`RESTRICT` for financial/order history so GDPR anonymization never breaks Revenue Ireland 6-year retention; `CASCADE` only for owned child aggregates like `cart_items`).
- **MVP Scope Alignment**: `store_settings` enforces a single-store singleton (`id = 1`). Columns such as `products.pricing_unit`, `order_items.actual_weight_grams`, and `products.is_age_restricted` are included for forward-compatibility, while complex variable-weight settlement and alcohol MUP workflows remain excluded from MVP unless confirmed in [OPEN_QUESTIONS.md](./OPEN_QUESTIONS.md).
- **Migrations**: Managed via **Alembic** (`alembic/versions/`) with deterministic SQLAlchemy constraint naming (`pk_`, `fk_`, `uq_`, `ix_`, `ck_`).

---

## 2. Proposed PostgreSQL Schema (Core Tables)

### 2.1 Auth & Customers

```sql
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE users (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email             VARCHAR(320) NOT NULL,
    password_hash     TEXT NOT NULL,
    role              VARCHAR(32) NOT NULL CHECK (role IN ('CUSTOMER', 'PICKER_STAFF', 'STORE_MANAGER', 'ADMIN')),
    is_active         BOOLEAN NOT NULL DEFAULT TRUE,
    email_verified_at TIMESTAMPTZ NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_users_email UNIQUE (email)
);

CREATE TABLE refresh_tokens (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id        UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash     CHAR(64) NOT NULL UNIQUE,
    family_id      UUID NOT NULL,
    expires_at     TIMESTAMPTZ NOT NULL,
    revoked_at     TIMESTAMPTZ NULL,
    replaced_by_id UUID NULL REFERENCES refresh_tokens(id),
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_refresh_tokens_user_family ON refresh_tokens(user_id, family_id);

CREATE TABLE password_reset_tokens (
    id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id    UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash CHAR(64) NOT NULL UNIQUE,
    expires_at TIMESTAMPTZ NOT NULL,
    used_at    TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_password_reset_tokens_user ON password_reset_tokens(user_id);

CREATE TABLE customer_profiles (
    id                        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id                   UUID NOT NULL UNIQUE REFERENCES users(id) ON DELETE RESTRICT,
    first_name                VARCHAR(100) NOT NULL,
    last_name                 VARCHAR(100) NOT NULL,
    phone                     VARCHAR(32) NOT NULL,
    default_substitution_pref VARCHAR(32) NOT NULL DEFAULT 'ALLOW_SIMILAR'
                              CHECK (default_substitution_pref IN ('ALLOW_SIMILAR', 'REFUND')),
    marketing_opt_in          BOOLEAN NOT NULL DEFAULT FALSE,
    anonymized_at             TIMESTAMPTZ NULL,
    created_at                TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE customer_addresses (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id    UUID NOT NULL REFERENCES customer_profiles(id) ON DELETE CASCADE,
    label          VARCHAR(64) NOT NULL,
    line_1         VARCHAR(200) NOT NULL,
    line_2         VARCHAR(200) NULL,
    city           VARCHAR(100) NOT NULL,
    county         VARCHAR(64) NOT NULL,
    eircode        VARCHAR(10) NOT NULL,
    delivery_notes VARCHAR(500) NULL,
    is_default     BOOLEAN NOT NULL DEFAULT FALSE,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_customer_addresses_customer_id ON customer_addresses(customer_id);
CREATE UNIQUE INDEX uq_customer_addresses_default
    ON customer_addresses(customer_id) WHERE is_default = TRUE;
```

### 2.2 Categories, Configurable VAT, Catalogue & Inventory

```sql
CREATE TABLE categories (
    id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    parent_id  UUID NULL REFERENCES categories(id) ON DELETE RESTRICT,
    name       VARCHAR(120) NOT NULL,
    slug       VARCHAR(140) NOT NULL UNIQUE,
    image_url  TEXT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0,
    is_active  BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_categories_no_self_parent CHECK (parent_id <> id)
);

CREATE TABLE tax_categories (
    id        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    code      VARCHAR(32) NOT NULL UNIQUE, -- Configurable by Admin/Accountant (e.g. ZERO, REDUCED, STANDARD)
    name      VARCHAR(100) NOT NULL,
    rate      NUMERIC(5, 4) NOT NULL CHECK (rate >= 0 AND rate <= 1),
    is_active BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE products (
    id                     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    category_id            UUID NOT NULL REFERENCES categories(id) ON DELETE RESTRICT,
    tax_category_id        UUID NOT NULL REFERENCES tax_categories(id) ON DELETE RESTRICT,
    sku                    VARCHAR(64) NOT NULL UNIQUE,
    barcode                VARCHAR(64) NULL,
    name                   VARCHAR(200) NOT NULL,
    slug                   VARCHAR(220) NOT NULL UNIQUE,
    brand                  VARCHAR(120) NULL,
    description            TEXT NULL,
    pricing_unit           VARCHAR(16) NOT NULL DEFAULT 'UNIT' CHECK (pricing_unit IN ('UNIT', 'KG')),
    unit_display_label     VARCHAR(64) NOT NULL,
    estimated_weight_grams INTEGER NULL CHECK (estimated_weight_grams IS NULL OR estimated_weight_grams > 0),
    unit_price_incl_vat    NUMERIC(12, 2) NOT NULL CHECK (unit_price_incl_vat >= 0),
    compare_at_price       NUMERIC(12, 2) NULL CHECK (compare_at_price IS NULL OR compare_at_price >= 0),
    deposit_amount_eur     NUMERIC(12, 2) NOT NULL DEFAULT 0.00 CHECK (deposit_amount_eur >= 0), -- Per-unit DRS deposit (0% VAT, non-discountable)
    allergens              TEXT[] NOT NULL DEFAULT '{}',
    dietary_tags           TEXT[] NOT NULL DEFAULT '{}',
    image_url              TEXT NULL,
    is_age_restricted      BOOLEAN NOT NULL DEFAULT FALSE,
    is_active              BOOLEAN NOT NULL DEFAULT TRUE,
    created_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at             TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_products_category_active ON products(category_id, is_active);
CREATE INDEX ix_products_name_trgm ON products USING GIN (name gin_trgm_ops);
CREATE INDEX ix_products_brand_trgm ON products USING GIN (brand gin_trgm_ops);
CREATE INDEX ix_products_search_tsv ON products USING GIN (
    to_tsvector('english', coalesce(name, '') || ' ' || coalesce(brand, '') || ' ' || coalesce(description, ''))
);

CREATE TABLE inventory_items (
    product_id          UUID PRIMARY KEY REFERENCES products(id) ON DELETE RESTRICT,
    on_hand_qty         NUMERIC(10, 3) NOT NULL DEFAULT 0 CHECK (on_hand_qty >= 0),
    reserved_qty        NUMERIC(10, 3) NOT NULL DEFAULT 0 CHECK (reserved_qty >= 0 AND reserved_qty <= on_hand_qty),
    low_stock_threshold NUMERIC(10, 3) NOT NULL DEFAULT 5 CHECK (low_stock_threshold >= 0),
    version             INTEGER NOT NULL DEFAULT 1,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE inventory_movements (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    product_id    UUID NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
    delta_qty     NUMERIC(10, 3) NOT NULL,
    reason        VARCHAR(32) NOT NULL CHECK (reason IN ('RESTOCK', 'STOCK_TAKE', 'ORDER_COMMIT', 'ORDER_CANCEL', 'DAMAGE', 'EXPIRY')),
    reference_id  UUID NULL,
    note          VARCHAR(300) NULL,
    actor_user_id UUID NULL REFERENCES users(id) ON DELETE RESTRICT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_inventory_movements_product_created ON inventory_movements(product_id, created_at DESC);
```

### 2.3 Cart, Promotions, Slots & Store Settings

```sql
CREATE TABLE store_settings (
    id                          SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    store_name                  VARCHAR(150) NOT NULL,
    min_order_eur               NUMERIC(12, 2) NOT NULL DEFAULT 0.00 CHECK (min_order_eur >= 0),
    delivery_fee_eur            NUMERIC(12, 2) NOT NULL DEFAULT 0.00 CHECK (delivery_fee_eur >= 0),
    free_delivery_threshold_eur NUMERIC(12, 2) NULL CHECK (free_delivery_threshold_eur IS NULL OR free_delivery_threshold_eur >= 0),
    collection_fee_eur          NUMERIC(12, 2) NOT NULL DEFAULT 0.00 CHECK (collection_fee_eur >= 0),
    delivery_vat_mode           VARCHAR(32) NULL DEFAULT NULL
                                CHECK (delivery_vat_mode IS NULL OR delivery_vat_mode IN ('STANDARD_23', 'PROPORTIONAL', 'ZERO_OR_EXEMPT')),
    vat_rounding_mode           VARCHAR(32) NULL DEFAULT NULL
                                CHECK (vat_rounding_mode IS NULL OR vat_rounding_mode IN ('LINE_LEVEL', 'BUCKET_LEVEL')),
    tax_config_confirmed        BOOLEAN NOT NULL DEFAULT FALSE,
    tax_confirmed_at            TIMESTAMPTZ NULL,
    allowed_eircode_prefixes    TEXT[] NOT NULL DEFAULT '{}',
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_store_settings_tax_confirmed CHECK (
        tax_config_confirmed = FALSE OR (delivery_vat_mode IS NOT NULL AND vat_rounding_mode IS NOT NULL)
    )
);

CREATE TABLE promotions (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    code                  VARCHAR(40) NOT NULL UNIQUE,
    discount_type         VARCHAR(16) NOT NULL CHECK (discount_type IN ('PERCENTAGE', 'FIXED_AMOUNT')),
    discount_value        NUMERIC(12, 2) NOT NULL CHECK (discount_value > 0),
    min_order_eur         NUMERIC(12, 2) NOT NULL DEFAULT 0.00 CHECK (min_order_eur >= 0),
    max_discount_eur      NUMERIC(12, 2) NULL CHECK (max_discount_eur IS NULL OR max_discount_eur > 0),
    max_total_uses        INTEGER NULL CHECK (max_total_uses IS NULL OR max_total_uses > 0),
    max_uses_per_customer INTEGER NOT NULL DEFAULT 1 CHECK (max_uses_per_customer > 0),
    current_uses          INTEGER NOT NULL DEFAULT 0 CHECK (current_uses >= 0),
    starts_at             TIMESTAMPTZ NOT NULL,
    ends_at               TIMESTAMPTZ NOT NULL,
    is_active             BOOLEAN NOT NULL DEFAULT TRUE,
    CONSTRAINT ck_promotions_dates CHECK (ends_at > starts_at)
);

CREATE TABLE carts (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id UUID NOT NULL UNIQUE REFERENCES customer_profiles(id) ON DELETE CASCADE,
    promo_code  VARCHAR(40) NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE cart_items (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    cart_id           UUID NOT NULL REFERENCES carts(id) ON DELETE CASCADE,
    product_id        UUID NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    quantity          NUMERIC(10, 3) NOT NULL CHECK (quantity > 0),
    substitution_pref VARCHAR(32) NOT NULL DEFAULT 'ALLOW_SIMILAR'
                      CHECK (substitution_pref IN ('ALLOW_SIMILAR', 'REFUND')),
    CONSTRAINT uq_cart_items_cart_product UNIQUE (cart_id, product_id)
);

CREATE TABLE fulfilment_slots (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    slot_type      VARCHAR(16) NOT NULL CHECK (slot_type IN ('DELIVERY', 'COLLECTION')),
    slot_date      DATE NOT NULL,
    starts_at      TIMESTAMPTZ NOT NULL,
    ends_at        TIMESTAMPTZ NOT NULL,
    cutoff_at      TIMESTAMPTZ NOT NULL,
    max_orders     INTEGER NOT NULL CHECK (max_orders > 0),
    reserved_count INTEGER NOT NULL DEFAULT 0 CHECK (reserved_count >= 0 AND reserved_count <= max_orders),
    is_blocked     BOOLEAN NOT NULL DEFAULT FALSE,
    CONSTRAINT ck_slots_window CHECK (ends_at > starts_at AND cutoff_at <= starts_at),
    CONSTRAINT uq_slots_type_starts UNIQUE (slot_type, starts_at)
);
CREATE INDEX ix_slots_date_type ON fulfilment_slots(slot_date, slot_type) WHERE is_blocked = FALSE;
```

### 2.4 Orders, Fulfilment, Payments, Idempotency, Outbox & Audit

```sql
CREATE TABLE orders (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    order_number          VARCHAR(32) NOT NULL UNIQUE,
    customer_id           UUID NOT NULL REFERENCES customer_profiles(id) ON DELETE RESTRICT,
    slot_id               UUID NOT NULL REFERENCES fulfilment_slots(id) ON DELETE RESTRICT,
    promotion_id          UUID NULL REFERENCES promotions(id) ON DELETE RESTRICT,
    fulfilment_type       VARCHAR(16) NOT NULL CHECK (fulfilment_type IN ('DELIVERY', 'COLLECTION')),
    status                VARCHAR(32) NOT NULL CHECK (status IN (
                              'PENDING_PAYMENT', 'CONFIRMED', 'PICKING', 'PACKED',
                              'OUT_FOR_DELIVERY', 'DELIVERED',
                              'READY_FOR_COLLECTION', 'COLLECTED',
                              'CANCELLED', 'PARTIALLY_REFUNDED'
                          )),
    subtotal_incl_vat     NUMERIC(12, 2) NOT NULL CHECK (subtotal_incl_vat >= 0),
    discount_amount       NUMERIC(12, 2) NOT NULL DEFAULT 0.00 CHECK (discount_amount >= 0),
    delivery_fee_incl_vat NUMERIC(12, 2) NOT NULL DEFAULT 0.00 CHECK (delivery_fee_incl_vat >= 0),
    delivery_fee_vat      NUMERIC(12, 2) NOT NULL DEFAULT 0.00 CHECK (delivery_fee_vat >= 0),
    deposit_total         NUMERIC(12, 2) NOT NULL DEFAULT 0.00 CHECK (deposit_total >= 0),
    vat_total             NUMERIC(12, 2) NOT NULL CHECK (vat_total >= 0),
    total_amount          NUMERIC(12, 2) NOT NULL CHECK (total_amount >= 0),
    customer_notes        VARCHAR(500) NULL,
    version               INTEGER NOT NULL DEFAULT 1,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_orders_customer_created ON orders(customer_id, created_at DESC);
CREATE INDEX ix_orders_status_slot ON orders(status, slot_id);

CREATE TABLE order_items (
    id                         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    order_id                   UUID NOT NULL REFERENCES orders(id) ON DELETE RESTRICT,
    product_id                 UUID NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
    product_name_snapshot      VARCHAR(200) NOT NULL,
    sku_snapshot               VARCHAR(64) NOT NULL,
    tax_category_code_snapshot VARCHAR(32) NOT NULL,
    pricing_unit               VARCHAR(16) NOT NULL CHECK (pricing_unit IN ('UNIT', 'KG')),
    ordered_qty                NUMERIC(10, 3) NOT NULL CHECK (ordered_qty > 0),
    picked_qty                 NUMERIC(10, 3) NULL CHECK (picked_qty IS NULL OR picked_qty >= 0),
    actual_weight_grams        INTEGER NULL CHECK (actual_weight_grams IS NULL OR actual_weight_grams >= 0),
    unit_price_incl_vat        NUMERIC(12, 2) NOT NULL CHECK (unit_price_incl_vat >= 0),
    discount_allocated         NUMERIC(12, 2) NOT NULL DEFAULT 0.00 CHECK (discount_allocated >= 0),
    vat_rate                   NUMERIC(5, 4) NOT NULL CHECK (vat_rate >= 0),
    vat_amount                 NUMERIC(12, 2) NOT NULL CHECK (vat_amount >= 0),
    deposit_amount             NUMERIC(12, 2) NOT NULL DEFAULT 0.00 CHECK (deposit_amount >= 0), -- Extended line deposit (products.deposit_amount_eur * ordered_qty)
    line_total                 NUMERIC(12, 2) NOT NULL CHECK (line_total >= 0),
    substitution_pref          VARCHAR(32) NOT NULL CHECK (substitution_pref IN ('ALLOW_SIMILAR', 'REFUND')),
    pick_status                VARCHAR(32) NOT NULL DEFAULT 'PENDING'
                               CHECK (pick_status IN ('PENDING', 'PICKED', 'SUBSTITUTED', 'OUT_OF_STOCK'))
);
CREATE INDEX ix_order_items_order_id ON order_items(order_id);

CREATE TABLE stock_reservations (
    id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    order_id   UUID NOT NULL REFERENCES orders(id) ON DELETE RESTRICT,
    product_id UUID NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
    qty        NUMERIC(10, 3) NOT NULL CHECK (qty > 0),
    status     VARCHAR(16) NOT NULL CHECK (status IN ('ACTIVE', 'COMMITTED', 'RELEASED', 'EXPIRED')),
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_stock_reservations_order_product UNIQUE (order_id, product_id)
);
CREATE INDEX ix_stock_reservations_active_exp ON stock_reservations(expires_at) WHERE status = 'ACTIVE';

CREATE TABLE substitution_records (
    id                       UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    order_item_id            UUID NOT NULL UNIQUE REFERENCES order_items(id) ON DELETE RESTRICT,
    original_product_id      UUID NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
    substitute_product_id    UUID NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
    substitute_name_snapshot VARCHAR(200) NOT NULL,
    original_unit_price      NUMERIC(12, 2) NOT NULL,
    substitute_unit_price    NUMERIC(12, 2) NOT NULL,
    refund_delta_eur         NUMERIC(12, 2) NOT NULL DEFAULT 0.00 CHECK (refund_delta_eur >= 0),
    picker_user_id           UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    created_at               TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE order_status_history (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    order_id           UUID NOT NULL REFERENCES orders(id) ON DELETE RESTRICT,
    from_status        VARCHAR(32) NULL,
    to_status          VARCHAR(32) NOT NULL,
    changed_by_user_id UUID NULL REFERENCES users(id) ON DELETE RESTRICT,
    reason             VARCHAR(300) NULL,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_order_status_history_order ON order_status_history(order_id, created_at);

CREATE TABLE delivery_fulfilments (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    order_id       UUID NOT NULL UNIQUE REFERENCES orders(id) ON DELETE RESTRICT,
    recipient_name VARCHAR(200) NOT NULL,
    phone          VARCHAR(32) NOT NULL,
    line_1         VARCHAR(200) NOT NULL,
    line_2         VARCHAR(200) NULL,
    city           VARCHAR(100) NOT NULL,
    county         VARCHAR(64) NOT NULL,
    eircode        VARCHAR(10) NOT NULL,
    delivery_notes VARCHAR(500) NULL,
    driver_name    VARCHAR(120) NULL,
    status         VARCHAR(32) NOT NULL DEFAULT 'PENDING'
                   CHECK (status IN ('PENDING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'FAILED')),
    pii_masked_at  TIMESTAMPTZ NULL,
    dispatched_at  TIMESTAMPTZ NULL,
    delivered_at   TIMESTAMPTZ NULL
);

CREATE TABLE collection_fulfilments (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    order_id            UUID NOT NULL UNIQUE REFERENCES orders(id) ON DELETE RESTRICT,
    pickup_code         VARCHAR(12) NOT NULL,
    staging_zone        VARCHAR(64) NULL,
    status              VARCHAR(32) NOT NULL DEFAULT 'STAGING'
                        CHECK (status IN ('STAGING', 'READY', 'COLLECTED')),
    ready_at            TIMESTAMPTZ NULL,
    collected_at        TIMESTAMPTZ NULL,
    verified_by_user_id UUID NULL REFERENCES users(id) ON DELETE RESTRICT
);

CREATE TABLE payments (
    id                       UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    order_id                 UUID NOT NULL UNIQUE REFERENCES orders(id) ON DELETE RESTRICT,
    stripe_payment_intent_id VARCHAR(128) NOT NULL UNIQUE,
    status                   VARCHAR(32) NOT NULL CHECK (status IN (
                                 'REQUIRES_PAYMENT', 'AUTHORIZED', 'SUCCEEDED',
                                 'FAILED', 'CANCELLED', 'PARTIALLY_REFUNDED', 'REFUNDED'
                             )),
    amount_authorized        NUMERIC(12, 2) NOT NULL CHECK (amount_authorized >= 0),
    amount_captured          NUMERIC(12, 2) NOT NULL DEFAULT 0.00 CHECK (amount_captured >= 0),
    amount_refunded          NUMERIC(12, 2) NOT NULL DEFAULT 0.00 CHECK (amount_refunded >= 0 AND amount_refunded <= amount_captured),
    currency                 CHAR(3) NOT NULL DEFAULT 'EUR' CHECK (currency = 'EUR'),
    created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at               TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE refunds (
    id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    payment_id           UUID NOT NULL REFERENCES payments(id) ON DELETE RESTRICT,
    order_id             UUID NOT NULL REFERENCES orders(id) ON DELETE RESTRICT,
    stripe_refund_id     VARCHAR(128) NULL UNIQUE,
    amount               NUMERIC(12, 2) NOT NULL CHECK (amount > 0),
    reason               VARCHAR(200) NOT NULL,
    status               VARCHAR(32) NOT NULL CHECK (status IN ('PENDING', 'SUCCEEDED', 'FAILED')),
    initiated_by_user_id UUID NULL REFERENCES users(id) ON DELETE RESTRICT,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE webhook_events (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    stripe_event_id VARCHAR(128) NOT NULL UNIQUE,
    event_type      VARCHAR(100) NOT NULL,
    payload_hash    CHAR(64) NOT NULL,
    status          VARCHAR(16) NOT NULL DEFAULT 'RECEIVED' CHECK (status IN ('RECEIVED', 'PROCESSED', 'FAILED')),
    received_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    processed_at    TIMESTAMPTZ NULL,
    CONSTRAINT ck_webhook_processed_at CHECK (
        (status = 'PROCESSED' AND processed_at IS NOT NULL) OR
        (status <> 'PROCESSED')
    )
);

CREATE TABLE idempotency_keys (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    key             VARCHAR(128) NOT NULL,
    user_id         UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    endpoint        VARCHAR(120) NOT NULL,
    request_hash    CHAR(64) NOT NULL,
    status          VARCHAR(16) NOT NULL CHECK (status IN ('IN_PROGRESS', 'COMPLETED')),
    response_status INTEGER NULL,
    response_body   JSONB NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at      TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_idempotency_user_endpoint_key UNIQUE (user_id, endpoint, key)
);

CREATE TABLE promotion_redemptions (
    id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    promotion_id         UUID NOT NULL REFERENCES promotions(id) ON DELETE RESTRICT,
    customer_id          UUID NOT NULL REFERENCES customer_profiles(id) ON DELETE RESTRICT,
    order_id             UUID NOT NULL UNIQUE REFERENCES orders(id) ON DELETE RESTRICT,
    discount_applied_eur NUMERIC(12, 2) NOT NULL CHECK (discount_applied_eur >= 0),
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_promo_redemptions_promo_cust ON promotion_redemptions(promotion_id, customer_id);

CREATE TABLE device_tokens (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id      UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    platform     VARCHAR(16) NOT NULL CHECK (platform IN ('ANDROID', 'IOS')),
    fcm_token    TEXT NOT NULL UNIQUE,
    is_active    BOOLEAN NOT NULL DEFAULT TRUE,
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE outbox_jobs (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    job_type         VARCHAR(64) NOT NULL,
    dedupe_key       VARCHAR(160) NULL UNIQUE,
    payload          JSONB NOT NULL,
    status           VARCHAR(16) NOT NULL DEFAULT 'PENDING'
                     CHECK (status IN ('PENDING', 'PROCESSING', 'SENT', 'DEAD_LETTER')),
    attempts         INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_attempts     INTEGER NOT NULL DEFAULT 5 CHECK (max_attempts > 0),
    next_retry_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    locked_by        VARCHAR(100) NULL,
    locked_at        TIMESTAMPTZ NULL,
    lease_expires_at TIMESTAMPTZ NULL,
    dead_lettered_at TIMESTAMPTZ NULL,
    last_error       TEXT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_outbox_jobs_poll ON outbox_jobs(next_retry_at) WHERE status = 'PENDING';
CREATE INDEX ix_outbox_jobs_stuck ON outbox_jobs(lease_expires_at) WHERE status = 'PROCESSING';

CREATE TABLE reconciliation_runs (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    period_start        TIMESTAMPTZ NOT NULL,
    period_end          TIMESTAMPTZ NOT NULL,
    stripe_net_eur      NUMERIC(12, 2) NOT NULL,
    ledger_net_eur      NUMERIC(12, 2) NOT NULL,
    discrepancy_count   INTEGER NOT NULL DEFAULT 0,
    discrepancies_json  JSONB NOT NULL DEFAULT '[]'::jsonb,
    status              VARCHAR(16) NOT NULL CHECK (status IN ('MATCHED', 'MISMATCH_FOUND')),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE audit_logs (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    actor_user_id UUID NULL REFERENCES users(id) ON DELETE RESTRICT,
    actor_role    VARCHAR(32) NULL,
    action        VARCHAR(80) NOT NULL,
    entity_type   VARCHAR(64) NOT NULL,
    entity_id     UUID NOT NULL,
    before_state  JSONB NULL,
    after_state   JSONB NULL,
    ip_address    INET NULL,
    request_id    VARCHAR(64) NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_audit_logs_entity ON audit_logs(entity_type, entity_id, created_at DESC);
```

### 2.5 Purchasing, Suppliers & Goods Receiving (Increment 3G.5)

```sql
CREATE TABLE suppliers (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    code           VARCHAR(40) NOT NULL UNIQUE,
    name           VARCHAR(160) NOT NULL,
    contact_name   VARCHAR(120) NULL,
    email          VARCHAR(255) NULL,
    phone          VARCHAR(40) NULL,
    lead_time_days INTEGER NOT NULL DEFAULT 2 CHECK (lead_time_days >= 0),
    is_active      BOOLEAN NOT NULL DEFAULT TRUE,
    notes          VARCHAR(500) NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE supplier_products (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    supplier_id        UUID NOT NULL REFERENCES suppliers(id) ON DELETE CASCADE,
    product_id         UUID NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
    supplier_sku       VARCHAR(64) NULL,
    unit_cost_excl_vat NUMERIC(12, 2) NOT NULL CHECK (unit_cost_excl_vat >= 0),
    min_order_qty      NUMERIC(10, 3) NOT NULL DEFAULT 1.000 CHECK (min_order_qty > 0),
    case_size          NUMERIC(10, 3) NULL CHECK (case_size IS NULL OR case_size > 0),
    is_preferred       BOOLEAN NOT NULL DEFAULT FALSE,
    is_active          BOOLEAN NOT NULL DEFAULT TRUE,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_supplier_products_supplier_product UNIQUE (supplier_id, product_id)
);
CREATE INDEX ix_supplier_products_product_id ON supplier_products(product_id);

CREATE TABLE purchase_orders (
    id                       UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    po_number                VARCHAR(32) NOT NULL UNIQUE,
    supplier_id              UUID NOT NULL REFERENCES suppliers(id) ON DELETE RESTRICT,
    status                   VARCHAR(24) NOT NULL CHECK (status IN (
                                 'DRAFT', 'SUBMITTED', 'PARTIALLY_RECEIVED', 'RECEIVED', 'CANCELLED'
                             )),
    expected_delivery_at     TIMESTAMPTZ NULL,
    notes                    VARCHAR(500) NULL,
    created_by_user_id       UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    submitted_by_user_id     UUID NULL REFERENCES users(id) ON DELETE RESTRICT,
    submitted_at             TIMESTAMPTZ NULL,
    cancelled_by_user_id     UUID NULL REFERENCES users(id) ON DELETE RESTRICT,
    cancelled_at             TIMESTAMPTZ NULL,
    cancellation_reason      VARCHAR(300) NULL,
    closed_short_by_user_id  UUID NULL REFERENCES users(id) ON DELETE RESTRICT,
    closed_short_at          TIMESTAMPTZ NULL,
    closed_short_reason      VARCHAR(300) NULL,
    received_at              TIMESTAMPTZ NULL,
    version                  INTEGER NOT NULL DEFAULT 1,
    created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at               TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_purchase_orders_supplier_status ON purchase_orders(supplier_id, status);
CREATE INDEX ix_purchase_orders_status_created ON purchase_orders(status, created_at DESC);

CREATE TABLE purchase_order_items (
    id                          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    purchase_order_id           UUID NOT NULL REFERENCES purchase_orders(id) ON DELETE CASCADE,
    product_id                  UUID NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
    sku_snapshot                VARCHAR(64) NOT NULL,
    product_name_snapshot       VARCHAR(200) NOT NULL,
    pricing_unit_snapshot       VARCHAR(16) NOT NULL CHECK (pricing_unit_snapshot IN ('UNIT', 'KG')),
    unit_display_label_snapshot VARCHAR(32) NOT NULL,
    supplier_sku_snapshot       VARCHAR(64) NULL,
    unit_cost_excl_vat_snapshot NUMERIC(12, 2) NOT NULL CHECK (unit_cost_excl_vat_snapshot >= 0),
    ordered_qty                 NUMERIC(10, 3) NOT NULL CHECK (ordered_qty > 0),
    accepted_qty                NUMERIC(10, 3) NOT NULL DEFAULT 0.000 CHECK (accepted_qty >= 0),
    damaged_qty                 NUMERIC(10, 3) NOT NULL DEFAULT 0.000 CHECK (damaged_qty >= 0),
    rejected_qty                NUMERIC(10, 3) NOT NULL DEFAULT 0.000 CHECK (rejected_qty >= 0),
    short_closed_qty            NUMERIC(10, 3) NOT NULL DEFAULT 0.000 CHECK (short_closed_qty >= 0),
    outstanding_qty             NUMERIC(10, 3) NOT NULL CHECK (outstanding_qty >= 0),
    CONSTRAINT uq_po_items_po_product UNIQUE (purchase_order_id, product_id),
    CONSTRAINT ck_po_items_qty_balance CHECK (accepted_qty + short_closed_qty + outstanding_qty = ordered_qty)
);
CREATE INDEX ix_po_items_po_id ON purchase_order_items(purchase_order_id);

CREATE TABLE goods_receipts (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    receipt_number      VARCHAR(32) NOT NULL UNIQUE,
    purchase_order_id   UUID NOT NULL REFERENCES purchase_orders(id) ON DELETE RESTRICT,
    idempotency_key     VARCHAR(128) NOT NULL,
    request_hash        VARCHAR(64) NOT NULL,
    received_by_user_id UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    notes               VARCHAR(500) NULL,
    received_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_goods_receipts_po_idempotency UNIQUE (purchase_order_id, idempotency_key)
);

CREATE TABLE goods_receipt_items (
    id                     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    goods_receipt_id       UUID NOT NULL REFERENCES goods_receipts(id) ON DELETE CASCADE,
    purchase_order_item_id UUID NOT NULL REFERENCES purchase_order_items(id) ON DELETE RESTRICT,
    product_id             UUID NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
    accepted_qty           NUMERIC(10, 3) NOT NULL DEFAULT 0.000 CHECK (accepted_qty >= 0),
    damaged_qty            NUMERIC(10, 3) NOT NULL DEFAULT 0.000 CHECK (damaged_qty >= 0),
    rejected_qty           NUMERIC(10, 3) NOT NULL DEFAULT 0.000 CHECK (rejected_qty >= 0),
    note                   VARCHAR(300) NULL,
    CONSTRAINT ck_goods_receipt_items_nonzero CHECK (accepted_qty + damaged_qty + rejected_qty > 0),
    CONSTRAINT uq_goods_receipt_items_receipt_po_item UNIQUE (goods_receipt_id, purchase_order_item_id)
);

-- Increment 3G.7: Refunds & Returns (Inventory Movement Extension + Dedicated Workflow Tables)
ALTER TABLE inventory_movements DROP CONSTRAINT reason;
ALTER TABLE inventory_movements ADD CONSTRAINT reason CHECK (
    reason IN ('RESTOCK', 'RETURN_RESTOCK', 'STOCK_TAKE', 'ORDER_COMMIT', 'ORDER_CANCEL', 'DAMAGE', 'EXPIRY')
);

CREATE TABLE refund_requests (
    id                        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    request_number            VARCHAR(32) NOT NULL UNIQUE,
    order_id                  UUID NOT NULL REFERENCES orders(id) ON DELETE RESTRICT,
    customer_id               UUID NOT NULL REFERENCES customer_profiles(id) ON DELETE RESTRICT,
    requested_by_user_id      UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    status                    VARCHAR(24) NOT NULL CHECK (status IN ('REQUESTED', 'UNDER_REVIEW', 'APPROVED', 'REFUNDED', 'REJECTED', 'CANCELLED')),
    reason_code               VARCHAR(40) NOT NULL CHECK (reason_code IN ('MISSING_ITEM', 'DAMAGED_OR_SPOILED', 'WRONG_ITEM', 'QUALITY_ISSUE', 'LATE_DELIVERY', 'CHANGED_MIND', 'OTHER')),
    reason                    VARCHAR(300) NOT NULL,
    requires_return           BOOLEAN NOT NULL DEFAULT false,
    requested_amount          NUMERIC(12, 2) NOT NULL CHECK (requested_amount > 0),
    approved_amount           NUMERIC(12, 2) NULL CHECK (approved_amount IS NULL OR approved_amount > 0),
    refund_id                 UUID NULL UNIQUE REFERENCES refunds(id) ON DELETE RESTRICT,
    approval_idempotency_key  VARCHAR(128) NULL,
    reviewed_by_user_id       UUID NULL REFERENCES users(id) ON DELETE RESTRICT,
    reviewed_at               TIMESTAMPTZ NULL,
    approved_by_user_id       UUID NULL REFERENCES users(id) ON DELETE RESTRICT,
    approved_at               TIMESTAMPTZ NULL,
    rejected_by_user_id       UUID NULL REFERENCES users(id) ON DELETE RESTRICT,
    rejected_at               TIMESTAMPTZ NULL,
    cancelled_by_user_id      UUID NULL REFERENCES users(id) ON DELETE RESTRICT,
    cancelled_at              TIMESTAMPTZ NULL,
    resolution_note           VARCHAR(300) NULL,
    version                   INTEGER NOT NULL DEFAULT 1,
    created_at                TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_refund_requests_order_created ON refund_requests(order_id, created_at DESC);
CREATE INDEX ix_refund_requests_status_created ON refund_requests(status, created_at DESC);

CREATE TABLE refund_request_items (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    refund_request_id UUID NOT NULL REFERENCES refund_requests(id) ON DELETE CASCADE,
    order_item_id     UUID NOT NULL REFERENCES order_items(id) ON DELETE RESTRICT,
    product_id        UUID NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
    requested_qty     NUMERIC(10, 3) NOT NULL CHECK (requested_qty > 0),
    requested_amount  NUMERIC(12, 2) NOT NULL CHECK (requested_amount > 0),
    approved_amount   NUMERIC(12, 2) NULL CHECK (approved_amount IS NULL OR approved_amount >= 0),
    reason            VARCHAR(200) NULL,
    CONSTRAINT uq_refund_request_items_req_order_item UNIQUE (refund_request_id, order_item_id)
);

CREATE TABLE return_requests (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    return_number           VARCHAR(32) NOT NULL UNIQUE,
    order_id                UUID NOT NULL REFERENCES orders(id) ON DELETE RESTRICT,
    customer_id             UUID NOT NULL REFERENCES customer_profiles(id) ON DELETE RESTRICT,
    refund_request_id       UUID NULL REFERENCES refund_requests(id) ON DELETE RESTRICT,
    requested_by_user_id    UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    return_method           VARCHAR(24) NOT NULL CHECK (return_method IN ('IN_STORE_DROP_OFF', 'DRIVER_PICKUP')),
    status                  VARCHAR(24) NOT NULL CHECK (status IN ('REQUESTED', 'AUTHORIZED', 'RECEIVED', 'INSPECTED', 'REJECTED', 'CANCELLED')),
    reason                  VARCHAR(300) NOT NULL,
    receive_idempotency_key VARCHAR(128) NULL,
    inspect_idempotency_key VARCHAR(128) NULL,
    authorized_by_user_id   UUID NULL REFERENCES users(id) ON DELETE RESTRICT,
    authorized_at           TIMESTAMPTZ NULL,
    received_by_user_id     UUID NULL REFERENCES users(id) ON DELETE RESTRICT,
    received_at             TIMESTAMPTZ NULL,
    inspected_by_user_id    UUID NULL REFERENCES users(id) ON DELETE RESTRICT,
    inspected_at            TIMESTAMPTZ NULL,
    rejected_by_user_id     UUID NULL REFERENCES users(id) ON DELETE RESTRICT,
    rejected_at             TIMESTAMPTZ NULL,
    cancelled_by_user_id    UUID NULL REFERENCES users(id) ON DELETE RESTRICT,
    cancelled_at            TIMESTAMPTZ NULL,
    notes                   VARCHAR(500) NULL,
    inspection_notes        VARCHAR(500) NULL,
    version                 INTEGER NOT NULL DEFAULT 1,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_return_requests_order_created ON return_requests(order_id, created_at DESC);
CREATE INDEX ix_return_requests_status_created ON return_requests(status, created_at DESC);
CREATE INDEX ix_return_requests_refund_request_id ON return_requests(refund_request_id);

CREATE TABLE return_items (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    return_id             UUID NOT NULL REFERENCES return_requests(id) ON DELETE CASCADE,
    order_item_id         UUID NOT NULL REFERENCES order_items(id) ON DELETE RESTRICT,
    product_id            UUID NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
    sku_snapshot          VARCHAR(64) NOT NULL,
    product_name_snapshot VARCHAR(200) NOT NULL,
    pricing_unit_snapshot VARCHAR(16) NOT NULL CHECK (pricing_unit_snapshot IN ('UNIT', 'KG')),
    requested_qty         NUMERIC(10, 3) NOT NULL CHECK (requested_qty > 0),
    received_qty          NUMERIC(10, 3) NOT NULL DEFAULT 0.000 CHECK (received_qty >= 0 AND received_qty <= requested_qty),
    restockable_qty       NUMERIC(10, 3) NOT NULL DEFAULT 0.000 CHECK (restockable_qty >= 0),
    damaged_qty           NUMERIC(10, 3) NOT NULL DEFAULT 0.000 CHECK (damaged_qty >= 0),
    disposed_qty          NUMERIC(10, 3) NOT NULL DEFAULT 0.000 CHECK (disposed_qty >= 0),
    inspection_note       VARCHAR(300) NULL,
    CONSTRAINT uq_return_items_return_order_item UNIQUE (return_id, order_item_id),
    CONSTRAINT ck_return_items_inspection_le_received CHECK (restockable_qty + damaged_qty + disposed_qty <= received_qty)
);
-- Cross-table PostgreSQL DEFERRABLE INITIALLY DEFERRED constraint triggers
-- (`trg_return_requests_inspection_exact` and `trg_return_items_inspection_exact` calling
-- `enforce_return_inspection_exact_qty()`) enforce that once `return_requests.status = 'INSPECTED'`,
-- every item satisfies `restockable_qty + damaged_qty + disposed_qty = received_qty`, and that
-- non-`INSPECTED` returns retain zero breakdown quantities (`SQLSTATE 23514`).

-- Increment 3G.10 (Migration `0012_customer_engagement` revising `0011_loyalty_and_rewards`):
-- Adds customer engagement & notification tables:
--   - `customer_notification_preferences` (1:1 per customer; `transactional_email_enabled`,
--     `marketing_email_consent` default FALSE, `consent_granted_at`, `consent_withdrawn_at`,
--     `consent_source`, `push_notifications_supported` FALSE placeholder)
--   - `marketing_consent_history` (append-only consent transition ledger protected by
--     PostgreSQL trigger `trg_marketing_consent_history_immutable`)
--   - `notifications` (persisted intent before provider call, `uq_notifications_idempotency_key`,
--     category/channel/status/attempts CHECK constraints, `outbox_job_id` link, `last_error`)
--   - `notification_delivery_attempts` (immutable per-attempt dispatch log linked to `notifications`)
--
-- Increment 3G.11 (Migration `0013_catalogue_enrichment` revising `0012_customer_engagement`):
-- Extends `products` (`ingredients_text`, `nutrition_info` JSONB, partial index `ix_products_barcode`),
-- adds external image provenance to `catalogue_media_assets` (`source_provider`, `source_external_id`,
-- `source_license`, `source_attribution`, `source_url`), and adds enrichment staging tables:
--   - `catalogue_enrichments` (`uq_catalogue_enrichments_pending_product`,
--     `uq_catalogue_enrichments_pending_barcode`, `uq_catalogue_enrichments_idempotency_key`,
--     `ix_catalogue_enrichments_raw_expires`, market vs origin metadata, sanitized `raw_snapshot`
--     with `raw_snapshot_expires_at` & `raw_snapshot_purged_at`, atomic `RETRYING` lease via
--     `retry_claimed_at`)
--   - `catalogue_enrichment_fields` (`uq_catalogue_enrichment_fields_name`, per-field
--     `existing_value` / `proposed_value` JSONB, `validation_status`, `review_status`)
--
-- Increment 3G.12.1 (Migration `0014_media_cleanup_checkpoints` revising `0013_catalogue_enrichment`):
-- Adds persistent resumable maintenance cursors and keyset pagination index:
--   - `catalogue_media_scan_checkpoints` (`scan_name` PK IN `('orphan_media', 'missing_media')`,
--     `scope_key`, `cursor_after_key`, `cursor_created_at`, `cursor_asset_id`, `updated_at`)
--   - `ix_catalogue_media_assets_created_id` on `catalogue_media_assets (created_at, id)`
--
-- Increment 3G.12.2 (Migration `0015_worker_heartbeats_and_observability` revising `0014_media_cleanup_checkpoints`):
-- Adds cross-instance PostgreSQL worker heartbeat snapshot & pending-age index:
--   - `worker_heartbeats` (`worker_id` PK, `worker_type`, `status` IN `('STARTING', 'RUNNING', 'DRAINING', 'STOPPED', 'ERROR')`,
--     `current_operation`, `last_heartbeat_at`, `last_started_at`, `last_success_at`, `last_progress_at`,
--     `last_operation`, `last_error`, `consecutive_failures`, `processed_count`, `retry_count`, `failed_count`,
--     `last_duration_ms`, `updated_at`)
--   - `ix_outbox_jobs_pending_created` partial index on `outbox_jobs (created_at)` WHERE `status = 'PENDING'`
```

---

## 3. Data Integrity, Retention & Operational Notes

1. **Global Deadlock-Free Lock Ordering**: Every multi-table transaction acquires `SELECT ... FOR UPDATE` row locks strictly in the order: **`orders` → `fulfilment_slots` → `inventory_items (ORDER BY product_id ASC)` → `stock_reservations (ORDER BY product_id ASC)`**.
2. **Webhook Processing Semantics**: On webhook receipt, the handler inserts `webhook_events` with `status = 'RECEIVED'` and `processed_at = NULL` (`ON CONFLICT DO NOTHING`) and locks the row `FOR UPDATE`. If `status = 'PROCESSED'`, it returns `200 OK` immediately as a duplicate. `status = 'PROCESSED'` and `processed_at = now()` are set **only at the end of the transaction** after all order, payment, inventory, and outbox mutations succeed; if the transaction rolls back, `processed_at` remains `NULL` so Stripe retries can reprocess cleanly.
3. **Concurrent Refund Aggregation Safety**: Before inserting a `refunds` row or calling Stripe, the refund service locks the parent `payments` row (`SELECT ... FROM payments WHERE id = :id FOR UPDATE`), computes `COALESCE(SUM(amount), 0)` across `refunds` where `status IN ('PENDING', 'SUCCEEDED')`, verifies `existing_total + new_refund <= payment.amount_captured`, and atomically increments `payments.amount_refunded` under that row lock (backed by `CHECK (amount_refunded <= amount_captured)`).
4. **DRS Deposit Semantics**: `products.deposit_amount_eur` stores the **per-unit** Irish DRS deposit (`0.00` if exempt). `order_items.deposit_amount` stores the **extended line deposit** (`deposit_amount_eur * ordered_qty`), which carries `0%` VAT and is excluded from promo discount calculations.
5. **Explicit Tax Configuration Guard**: `store_settings.delivery_vat_mode` and `store_settings.vat_rounding_mode` default to `NULL` with `tax_config_confirmed = FALSE`. Checkout is blocked until an administrator confirms accountant-approved settings (`OQ-03`, `OQ-04`).
6. **Append-Only Audit Trail**: In production, the application PostgreSQL role is granted `SELECT, INSERT` only on `audit_logs` (no `UPDATE` or `DELETE` privileges), enforced alongside a `BEFORE UPDATE OR DELETE` PostgreSQL trigger rejecting mutations. Role provisioning and `SELECT, INSERT`-only privilege grants for `audit_logs` must be enforced by deployment/IaC rather than Alembic schema migrations.
7. **6-Year Financial Retention vs. GDPR**: `orders`, `order_items`, `payments`, and `refunds` use `ON DELETE RESTRICT` referencing `customer_profiles`, allowing PII fields to be scrubbed in `users`/`customer_profiles`/`customer_addresses` without destroying tax/VAT accounting history.
8. **Notification Privacy, Legacy Backfill & GDPR Scrubbing Retention Policy**:
   - **Legacy Backfill (`0012_customer_engagement`)**: Existing `customer_profiles` backfill `customer_notification_preferences` without fabricating timestamps (`marketing_consent_granted_at = NULL`, `marketing_consent_source = 'LEGACY_PROFILE'` when opted in, `NULL` otherwise) and insert **zero** synthetic `marketing_consent_history` action rows.
   - **`marketing_consent_history`**: Remains append-only (`BEFORE DELETE` always rejected); `trg_marketing_consent_history_immutable` permits `UPDATE` **solely** after `customer_profiles.anonymized_at IS NOT NULL` and strictly to erase identifying metadata (`ip_address = NULL`, `actor_user_id = NULL`, `request_id = NULL`) while preserving immutable consent evidence (`id`, `customer_id`, `consent_granted`, `source`, `recorded_at`).
   - **`notifications` & `notification_delivery_attempts`**: Retain non-PII operational telemetry (`event_type`, `category`, `order_id`, `order_number`, `status`, `attempts`, timestamps, `provider_name`) while erasing/redacting personal or identifying content on GDPR anonymization (`user_id = NULL`, `recipient_domain = NULL`, `subject = '[REDACTED]'`, `summary = '[REDACTED]'`, `notifications.last_error = NULL`, `notification_delivery_attempts.error_message = NULL`). Live error sanitization also redacts email addresses at capture time.
   - **`outbox_jobs.payload`**: Strips PII/secret keys (`email`, `to_email`, `encrypted_reset_token`, `pickup_code`, `fcm_tokens`, `driver_name`, `reason`, `resolution_note`, `subject`, `body`, `summary`) and clears `last_error` on GDPR anonymization.
