# Open Questions, Assumptions & Decision Owners

> [!IMPORTANT]
> No unresolved business, tax, or regulatory rules have been silently assumed as final. Every open decision is classified into **Category A (Development Blockers)**, **Category B (MVP Scope Confirmations)**, or **Category C (Production Launch Blockers)** with an explicit **Decision Owner** and **Target Deadline**.
> Local foundation, database schema, and authentication development (`Week 1`) are **not blocked** by Category C production accounts or Category A tax/catalogue decisions. However, `store_settings.tax_config_confirmed` remains `FALSE` (and `delivery_vat_mode` / `vat_rounding_mode` remain `NULL`) so checkout is explicitly blocked until accountant-approved rules are configured.

---

## Category A — Development Blockers (Required Before Affected Module Implementation)

| ID | Topic | Question / Decision Required | Affected Functionality | Decision Owner | Deadline | Configurable Design (No Hardcoded Rules) |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **OQ-01** | **Irish Deposit Return Scheme (DRS / Re-turn)** | Confirm eligible bottle/can SKUs (€0.15 / €0.25 per unit), exact receipt presentation, and VAT-exempt / non-discountable treatment. | Catalogue pricing, Cart, Checkout & VAT math (Week 2+) | Store Owner + Irish Tax Advisor | Before Week 2 | `products.deposit_amount_eur` (per unit) and `order_items.deposit_amount` (extended line total = `deposit_amount_eur * ordered_qty`), `0%` VAT, excluded from promo discounts. |
| **OQ-03** | **Irish VAT Categories & Rounding Method** | Confirm exact Revenue Ireland VAT rates per product category and whether VAT extraction uses **line-level** or **per-rate-bucket** rounding. | Catalogue VAT assignment, Checkout & VAT Reporting (Week 2+) | Irish Tax Advisor / Accountant | Before Week 2 | Rates live strictly in DB `tax_categories`; `store_settings.vat_rounding_mode` (`LINE_LEVEL` \| `BUCKET_LEVEL`) defaults to `NULL` until confirmed. |
| **OQ-04** | **VAT Treatment on Delivery Fees** | Confirm how Revenue Ireland VAT applies to home delivery fees on mixed-VAT baskets (`STANDARD_23`, `PROPORTIONAL`, or `ZERO_OR_EXEMPT`). | Checkout & VAT Reporting (Week 3+) | Irish Tax Advisor / Accountant | Before Week 3 | `store_settings.delivery_vat_mode` defaults to `NULL` (`tax_config_confirmed = FALSE`); checkout blocks until explicitly confirmed. |
| **OQ-06** | **Substitution Workflow & Price Delta** | Confirm pre-selected preference (`ALLOW_SIMILAR` / `REFUND`) without live wait, and whether minor upward price deltas are absorbed by the store or avoided. | Picking & Substitutions (Week 5) | Store Owner | Before Week 5 | `substitution_records.refund_delta_eur` refunds downward price deltas; never overcharges customer without authorization. |
| **OQ-07** | **Checkout Hold TTL & Expiry Race Policy** | Confirm 15-minute checkout hold TTL and automatic full refund if a Stripe `payment_intent.succeeded` webhook arrives after reservation expiry. | Checkout & Recovery Worker (Week 4) | Technical Lead + Store Owner | Before Week 4 | 15-min `stock_reservations.expires_at`; late-payment race triggers automatic refund (`EXPIRY_RACE_AUTO_REFUND`) to guarantee zero overselling. |
| **OQ-08** | **Customer Self-Cancellation Cutoff** | Confirm cutoff rule for customer self-cancellation (`CONFIRMED` status and `now() < slot.cutoff_at`). | Orders & Refunds (Week 5) | Store Owner | Before Week 5 | Enforced via `fulfilment_slots.cutoff_at` before transition to `PICKING`. |
| **OQ-09** | **Delivery Coverage Area (Eircodes)** | Provide exact serviceable Eircode routing keys (e.g., `D01`, `D02`) and/or max delivery radius. | Address validation & Checkout (Week 3) | Store Owner | Before Week 3 | Stored in `store_settings.allowed_eircode_prefixes`. |
| **OQ-10** | **Delivery Fee, Collection Fee & Min Order** | Confirm minimum order (€), delivery fee (€), free-delivery threshold (€), and collection fee (€). | Cart & Checkout (Week 3) | Store Owner | Before Week 3 | Configurable columns in `store_settings`; placeholders only until confirmed. |
| **OQ-11** | **Slot Capacity Model** | Confirm order-count (`max_orders`) capacity limit per slot for MVP. | Slots & Checkout (Week 3) | Store Owner | Before Week 3 | `fulfilment_slots.max_orders` enforced via DB constraint. |
| **OQ-12** | **Separate vs. Shared Picking Slots** | Confirm independent capacities for `DELIVERY` and `COLLECTION` slot pools. | Slots & Picking Queue (Week 3) | Store Owner | Before Week 3 | Separate `slot_type` pools (`DELIVERY` \| `COLLECTION`). |
| **OQ-14** | **Guest Checkout vs. Account Required** | Confirm authenticated account requirement at checkout (with guest browsing + local cart merge on login). | Cart & Checkout (Week 3) | Store Owner + Product Lead | Before Week 3 | `carts.customer_id` + `POST /cart/merge`. |
| **OQ-17** | **GDPR PII Masking Retention Window** | Confirm retention period before masking delivery recipient PII (`delivery_fulfilments.pii_masked_at`) after terminal fulfilment/dispute window, alongside 6-year Irish Revenue ledger retention. | GDPR Deletion & Delivery Manifest (Week 6) | Store Owner / Data Protection Lead | Before Week 6 | Financial tables retain `ON DELETE RESTRICT` anonymized `customer_id`; delivery PII masked once terminal + retention window passes. |

---

## Category B — MVP Scope Confirmations (Explicitly Excluded From 8-Week MVP)

These features are **explicitly excluded from MVP** to protect the €15,000–€25,000 budget and 8-week schedule. Any request to include them requires formal scope/budget/timeline re-baselining:

| ID / Area | Excluded Capability | Decision Owner | Confirmation Required Before | MVP Baseline Position |
| :--- | :--- | :--- | :--- | :--- |
| **`OQ-02`** | **Alcohol & Age-Restricted Sales** | Store Owner + Legal Counsel | Week 2 (Catalogue) | **Excluded from MVP.** `products.is_age_restricted` column reserved only; no Minimum Unit Pricing (MUP), restricted sale hours, or 18+ ID checks built in MVP. |
| **`OQ-05`** | **Complex Variable-Weight Settlement** | Store Owner + Technical Lead | Week 2 (Catalogue) / Week 4 (Checkout) | **Excluded from MVP.** Store sells pre-packed / fixed-price packs (`pricing_unit = UNIT`); Stripe `capture_method=manual` + post-weighing delta capture/refund deferred to Phase 2. |
| **`OQ-13`** | **EPOS Hardware Integration** | Store Owner | Week 2 (Inventory) | **Excluded from MVP.** No live till/POS sync, scanner drivers, or thermal printer SDKs; managed via Admin Portal + CSV stock-takes + safety-stock thresholds. |
| **Scope-04** | **Multi-Store Support** | Store Owner | Phase 0 / Baseline | **Excluded from MVP.** Single physical store (`store_settings` singleton `id = 1`). |
| **Scope-05** | **Marketplace Functionality** | Store Owner | Phase 0 / Baseline | **Excluded from MVP.** Single merchant; no third-party sellers or split payouts. |
| **Scope-06** | **Advanced Promotional Campaigns** | Store Owner | Week 3 (Promotions) | **Excluded from MVP.** Percentage & fixed-amount promo codes only; no BOGOF, multi-buy, or loyalty points. |
| **Scope-07** | **Native Driver Application** | Store Owner | Week 5 (Delivery) | **Excluded from MVP.** No driver mobile app or live GPS tracking; Admin Portal delivery manifest + status updates only. |

---

## Category C — Production Launch Blockers (Do NOT Block Local Foundation or Auth Dev)

| ID | Requirement | Decision Owner | Target Initiation | Impact |
| :--- | :--- | :--- | :--- | :--- |
| **OQ-15** | **Stripe Ireland KYB, AWS EU Account, Apple Developer, Google Play Console & Legal URLs** | Store Owner | Week 1 Day 1 (parallel track) | Does **not** block local Docker/PostgreSQL/Auth/TDD development, but 1–2 week external verification blocks staging/production payments and Week 7–8 mobile store submissions. |
| **OQ-16** | **AWS SES Sending Domain & Production Access (`eu-west-1`)** | Store Owner + Tech Ops | Week 1 (parallel track) | Local dev uses Mailpit; SES production approval is required before staging/live customer email delivery. |
