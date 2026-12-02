# Open Questions, Assumptions & Decision Owners

> [!IMPORTANT]
> No unresolved business, tax, or regulatory rules have been silently assumed as final. Every open question below has an explicit **Decision Owner**, **Target Decision Deadline**, **Current Architectural Assumption**, and **MVP Scope Impact**.
> **Phase 1 coding must not finalize tax rates, variable-weight settlement, or alcohol logic until the blocking items marked `PHASE-1 BLOCKER` are confirmed.**

---

## 1. Decision Governance & MVP Scope Baseline

| Exclusion Area | MVP Default Position | Change Control Rule |
| :--- | :--- | :--- |
| **Single Store** | Single physical store (`store_settings` singleton). Multi-store explicitly excluded. | Requires Phase 2 re-architecture. |
| **Marketplace** | Single merchant only; no third-party vendors or split payouts. | Explicitly excluded from MVP. |
| **Promotions** | Percentage & fixed-amount promo codes only. No BOGOF, multi-buy, or loyalty points. | Deferred to Phase 2. |
| **EPOS Integration** | No live EPOS/till hardware integration; CSV stock import/export + Admin Portal. | Deferred to Phase 2. |
| **Driver App** | No native driver app or live GPS tracking; Admin Portal manifest + status updates. | Deferred to Phase 2. |
| **Variable-Weight Settlement** | **Excluded from MVP** (sell pre-packed/fixed-price items) unless `OQ-05` is explicitly confirmed with scope trade-off. | `PHASE-1 BLOCKER` |
| **Alcohol Sales** | **Excluded from MVP** unless `OQ-02` is explicitly confirmed with MUP & age-check scope addition. | `PHASE-1 BLOCKER` |

---

## 2. Irish Tax, Regulatory & Legal Questions

| ID | Topic | Question / Decision Required | Decision Owner | Deadline | Current Assumption (If Pending) | Blocker? |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **OQ-01** | **Irish Deposit Return Scheme (DRS / Re-turn)** | Does the store sell containers subject to Ireland's DRS (€0.15 for 150ml–500ml, €0.25 for >500ml–3L)? Confirm exact receipt display and VAT exemption treatment of deposits. | Store Owner + Irish Tax Advisor | Before Week 2 (Catalogue) | Model optional `deposit_amount_eur` (`0.00` default) per product as non-discountable, 0%-VAT line item. | Yes (Catalogue/Math) |
| **OQ-02** | **Alcohol & Age-Restricted Sales** | Will the store sell alcohol or age-restricted items in MVP? If yes, Irish Minimum Unit Pricing (MUP), restricted sale/delivery hours, and 18+ ID verification rules are mandatory. | Store Owner + Legal Counsel | Before Phase 1 | **Excluded from MVP.** `is_age_restricted` column reserved in schema, but MUP/hour-gating workflows are not built in MVP. | **PHASE-1 BLOCKER** |
| **OQ-03** | **Irish VAT Categories & Rounding Method** | Confirm exact Revenue Ireland VAT rates per grocery category (e.g., 0%, 9%, 13.5%, 23%) and whether VAT extraction uses **line-item rounding** or **per-VAT-rate-bucket total rounding**. | Irish Tax Advisor / Accountant | Before Week 2 (Pricing/VAT) | Rates are stored strictly in configurable `tax_categories` table (never hardcoded); default backwards extraction uses `ROUND_HALF_UP` per line, verified with accountant. | **PHASE-1 BLOCKER** |
| **OQ-04** | **VAT Treatment on Delivery Fees** | Confirm how Revenue Ireland VAT applies to delivery fees on mixed-VAT grocery baskets (e.g., standard 23% vs proportional basket apportionment vs zero-rated). | Irish Tax Advisor / Accountant | Before Week 3 (Checkout) | Configurable `delivery_vat_mode` setting (`STANDARD_23`, `PROPORTIONAL`, `ZERO_OR_EXEMPT`); not hardcoded in domain services. | **PHASE-1 BLOCKER** |
| **OQ-17** | **GDPR PII Retention & Delivery Manifest Masking** | Confirm exact retention window before masking delivery recipient PII (`recipient_name`, `phone`, street address) on fulfilled `delivery_fulfilments`, balanced against Irish Revenue 6-year financial retention and customer support dispute windows. | Store Owner / Data Protection Lead | Before Week 6 (GDPR) | Financial records (`orders`, `order_items`, `payments`, `refunds`) retained 6 years with anonymized customer link; delivery PII masked upon customer deletion once order is terminal + dispute window (e.g., 90 days) passes. | No (Pre-Week 6) |

---

## 3. Grocery Operations, Concurrency & Payments

| ID | Topic | Question / Decision Required | Decision Owner | Deadline | Current Assumption (If Pending) | Blocker? |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **OQ-05** | **Variable-Weight Products** | Are fresh meat/deli/produce sold as **pre-packed fixed-price packs** in MVP (Option A), or loose weighed items requiring Stripe `capture_method=manual` pre-authorization + post-weighing capture/refund (Option B)? | Store Owner + Technical Lead | Before Phase 1 | **Option A (MVP Scope Protection)**: Complex variable-weight Stripe manual-capture settlement is excluded from MVP; schema reserves `pricing_unit` & `actual_weight_grams` for Phase 2. | **PHASE-1 BLOCKER** |
| **OQ-06** | **Substitution Workflow** | When an item is out of stock during picking, does the picker follow a pre-selected customer preference (`ALLOW_SIMILAR` / `REFUND`) without waiting, and how are minor upward price differences handled? | Store Owner | Before Week 5 (Picking) | Pre-selected preference (`ALLOW_SIMILAR` / `REFUND`); if substitute is cheaper, refund difference; if more expensive, store absorbs minor delta or marks `OUT_OF_STOCK` (cannot overcharge without re-auth). | No (Pre-Week 5) |
| **OQ-07** | **Checkout Hold TTL & Expiry Race Policy** | Confirm 15-minute checkout stock/slot hold duration. Confirm whether an expired reservation whose Stripe webhook arrives late should always auto-refund (zero oversell) or attempt re-reservation if stock remains. | Technical Lead + Store Owner | Before Phase 1 | 15-minute TTL; if `payment_intent.succeeded` arrives after reservation expired & order cancelled, system executes **automatic full refund** to guarantee zero overselling/overbooking. | No (Technical Default) |
| **OQ-08** | **Customer Self-Cancellation Cutoff** | Up to what point can a customer self-cancel for an automatic full refund? | Store Owner | Before Week 5 | Permitted while order status is `CONFIRMED` AND `now() < slot.cutoff_at`. Once `PICKING` starts, store manager handles cancellation. | No (Pre-Week 5) |

---

## 4. Fulfilment, Slots, Accounts & Launch Dependencies

| ID | Topic | Question / Decision Required | Decision Owner | Deadline | Current Assumption (If Pending) | Blocker? |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **OQ-09** | **Delivery Coverage Area** | Provide the exact list of serviceable **Eircode routing keys** (e.g., `D01`, `D02`) and/or max delivery radius. | Store Owner | Before Week 3 | Configurable `allowed_eircode_prefixes` list in `store_settings`. | No (Pre-Week 3) |
| **OQ-10** | **Delivery Fee, Collection Fee & Min Order** | Confirm minimum order value (€), standard delivery fee (€), free-delivery threshold (€), and collection fee (€). | Store Owner | Before Week 3 | Configurable in `store_settings` (placeholders only in docs, not hardcoded). | No (Pre-Week 3) |
| **OQ-11** | **Slot Capacity Model** | Confirm whether slot capacity is capped by order count (`max_orders`) only for MVP. | Store Owner | Before Week 3 | `max_orders` per slot; separate `DELIVERY` and `COLLECTION` slot pools (`OQ-12`). | No (Pre-Week 3) |
| **OQ-12** | **Separate vs. Shared Picking Slots** | Confirm whether delivery and collection slots have independent order limits or share a single picker cap. | Store Owner | Before Week 3 | Independent `slot_type` capacities in `fulfilment_slots`. | No (Pre-Week 3) |
| **OQ-13** | **EPOS / Inventory Sync Confirmation** | Confirm acceptance that MVP has **no live EPOS hardware sync** and relies on Admin Portal + CSV stock-takes + safety stock buffers. | Store Owner | Before Phase 1 | Excluded from MVP; safety-stock threshold recommended. | **PHASE-1 BLOCKER** |
| **OQ-14** | **Guest Checkout vs. Account Required** | Confirm whether MVP requires customer registration/login before checkout (with guest browsing & local cart merge on login). | Store Owner + Product Lead | Before Week 3 | Authenticated customer required at checkout; guest cart merges on login. | No (Pre-Week 3) |
| **OQ-15** | **Store Legal, Apple, Google & Stripe KYB Accounts** | Confirm ownership and Week 1 initiation of: Apple Developer Account, Google Play Console, Stripe Ireland KYB, AWS EU account, domain DNS, Privacy Policy & Terms URLs. | Store Owner | Week 1 Day 1 | External review/KYB takes 1–2 weeks; delays block production Stripe & mobile store launch. | **PHASE-1 BLOCKER** |
| **OQ-16** | **Transactional Email Domain & SES Access** | Confirm sending domain (e.g., `orders@<store>.ie`) and request AWS SES production access in `eu-west-1`. | Store Owner + Tech Ops | Week 1 | AWS SES (`eu-west-1`) behind email adapter. | No (Week 1 Ops) |
