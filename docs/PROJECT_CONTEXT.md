# Project Context — Irish Single-Store Grocery Commerce Platform

## 1. Executive Summary

This document establishes the business, operational, technical, and financial context for Phase 0 (Discovery & Architecture) of a production-grade grocery commerce platform for a new single-store grocery retail startup in Ireland.

The platform unifies four client touchpoints over a single modular monolithic backend:
- **Customer Mobile Applications**: Native-compiled iOS and Android apps (Flutter / Dart).
- **Customer Responsive Web Storefront**: SEO-friendly, mobile-first storefront (Next.js / React / TypeScript).
- **Store Administration & Operations Portal**: Web portal for catalogue, inventory, pricing/VAT, slot management, picking/packing, substitutions, fulfilment, refunds, and reporting (Next.js / React / TypeScript).
- **Centralized Backend API & Database**: Python / FastAPI modular monolith backed by PostgreSQL, deployed in an AWS EU region (`eu-west-1`, Dublin) for low latency and GDPR data residency.

---

## 2. Business & Market Context

| Dimension | Specification | Architectural Implication |
| :--- | :--- | :--- |
| **Business Model** | Single physical grocery store startup | No multi-tenant or multi-warehouse inventory splitting required in MVP; keep `store_id` / config extensible where cheap, without multi-store complexity. |
| **Jurisdiction** | Ireland | Must comply with Irish Revenue VAT categories (0%, 9%, 13.5%, 23%), GDPR (EU data residency), Strong Customer Authentication (PSD2 / SCA via Stripe), and Irish addressing (Eircode). |
| **Currency** | Euro (`EUR` / `€`) | All internal calculations use `Decimal` (2 decimal places for currency, 4 for VAT rates, 3 for weights). Stripe amounts converted to integer minor units (cents) only at gateway boundary. |
| **Customer Scale** | 500 – 5,000 registered customers | Moderate concurrency (~5–30 req/s peak, localized around evening/weekend slot openings). A single well-indexed PostgreSQL instance + 2 stateless API containers easily handles 10x this load. |
| **Fulfilment Modes** | Home Delivery & Store Collection (Click & Collect) | Unified order pipeline branching into delivery dispatch vs collection pickup readiness, each governed by configurable time-slot capacities. |
| **Target Delivery** | 8 Weeks to MVP | Demands strict MVP scope discipline, avoidance of distributed systems overhead, and parallel frontend/backend development from Week 2. |
| **Budget Envelope** | €15,000 – €25,000 (Target midpoint: €20,000) | Requires lean team structure, off-the-shelf managed services (Stripe, FCM, AWS RDS), shared UI components between Web & Admin, and zero bespoke infrastructure tooling. |

---

## 3. Stakeholders & User Personas

| Persona | Channel | Primary Goals |
| :--- | :--- | :--- |
| **Retail Shopper** | Android, iOS, Web | Browse categories/products, search, check stock/pricing, manage cart, apply promo codes, select delivery/collection slot, pay securely via Apple Pay / Google Pay / Card, track order & substitutions. |
| **Store Picker / Packer** | Admin Portal (Tablet/Desktop) | View prioritized orders by upcoming slot, pick fixed & variable-weight items, record actual weights, propose/execute substitutions, mark orders ready for dispatch or collection. |
| **Delivery Driver / Dispatch** | Admin Portal / Printed or Mobile Manifest | View assigned home-delivery orders for a slot, verify Eircode/address & delivery notes, mark orders out-for-delivery and delivered. |
| **Store Manager / Admin** | Admin Portal | Manage product catalogue, categories, Irish VAT classes, stock adjustments, delivery fees, slot schedules/capacities, promotions, refunds, and daily/weekly sales & VAT reports. |
| **Technical Operations** | AWS / GitHub Actions | Deploy updates safely via CI/CD, monitor health/logs/errors, manage backups and secrets. |

---

## 4. Approved Technology Stack

| Layer | Technology | Rationale |
| :--- | :--- | :--- |
| **Backend Runtime & Framework** | Python 3.12+, FastAPI, Pydantic v2 | Rapid development, strong typing, async I/O, automatic OpenAPI schema generation for TypeScript/Dart client sync. |
| **Persistence & Migrations** | PostgreSQL 16, SQLAlchemy 2.x, Alembic | ACID transactions, `SELECT ... FOR UPDATE` row locking to prevent overselling, native `NUMERIC` exact decimal support, explicit constraints. |
| **Testing & Static Analysis** | Pytest, Ruff, Mypy | Strict TDD workflow, fast linting/formatting, static type checking across domain and API layers. |
| **Web Storefront & Admin** | Next.js (App Router), React, TypeScript | SSR/SEO for public grocery catalogue; fast SPA-like experience for Admin Portal; shared TypeScript API types and validation. |
| **Mobile Apps** | Flutter, Dart | Single codebase targeting Android and iOS within the 8-week / €20k budget constraint. |
| **Payments** | Stripe (EUR, PaymentIntents, Webhooks, Apple Pay / Google Pay) | Built-in PSD2/3DS2 SCA compliance in Ireland/EU, native Flutter & Web SDKs, idempotent API, reliable refund primitives. |
| **Push Notifications** | Firebase Cloud Messaging (FCM) | Cross-platform push notifications for order confirmations, substitution alerts, and delivery/collection status updates. |
| **Infrastructure & CI/CD** | Docker, GitHub Actions, AWS (`eu-west-1` Dublin) | Reproducible builds, automated test/lint gates on PRs, EU data residency for GDPR. |

---

## 5. MVP Scope vs. Future Enhancements

To deliver a production-grade platform within **8 weeks** and **€15,000–€25,000**, features must be strictly partitioned between **MVP (Phase 1–4)** and **Post-MVP (Phase 2+)**.

### 5.1 In Scope for MVP (8-Week Launch)
1. **Auth & Accounts**: Email/password registration & login, JWT access + refresh tokens, password reset, saved delivery addresses (with Eircode), customer profile, RBAC (`CUSTOMER`, `PICKER_STAFF`, `STORE_MANAGER`, `ADMIN`).
2. **Catalogue & Categories**: Hierarchical categories (2 levels: Department → Category), product listings with SKU/barcode, brand, unit size, allergen/dietary tags, images, search & filtering.
3. **Pricing & Irish VAT**: Tax-inclusive retail display prices (`EUR`) with explicit VAT category assignment (0%, 9%, 13.5%, 23%) and line-item VAT breakdown for receipts and accounting exports.
4. **Inventory & Anti-Overselling**: Real-time available stock tracking, pessimistic row-level locking during checkout confirmation, low-stock thresholds, manual stock adjustments with audit reason codes.
5. **Fixed & Variable-Weight Support**: Full support for fixed-unit items; foundational support for variable-weight items (ordered by estimated weight/portion, weighed during picking, reconciled via refund or manual-capture settlement—exact mechanism subject to [OPEN_QUESTIONS.md](./OPEN_QUESTIONS.md)).
6. **Cart & Checkout**: Persistent authenticated cart (+ guest cart merge on login), delivery vs collection mode selection, slot reservation during checkout, promo code application, delivery fee calculation (flat or free-above-threshold).
7. **Payments & Refunds**: Stripe PaymentIntents (Card, Apple Pay, Google Pay) with idempotency keys, signed webhook verification, full and partial refunds initiated from Admin Portal.
8. **Orders, Picking & Substitutions**: Auditable state machine, picking list grouped by slot, picker out-of-stock / substitution workflow, customer notification on substitution/status change.
9. **Delivery & Collection Slots**: Configurable recurring slot templates + date overrides, per-slot order capacity limits, order cutoff enforcement, Eircode/radius validation.
10. **Promotions**: Percentage and fixed-amount discount codes with validity dates, minimum basket spend, and max redemptions.
11. **Notifications**: FCM push notifications (mobile) + transactional email (order confirmation, receipt, substitution, ready-for-collection/out-for-delivery).
12. **Admin & Reporting**: Product/stock/slot/promo CRUD, order fulfillment board, VAT summary export (CSV), daily sales & stock alerts.

### 5.2 Explicitly Deferred to Post-MVP (Future Enhancements)
- Dedicated native Driver mobile app with live GPS van tracking and turn-by-turn route optimization (MVP uses Admin dispatch manifest + status updates).
- Complex promotional engines (e.g., "3 for €5", "Buy One Get One Free", loyalty points, referral credits).
- Recurring grocery subscriptions / scheduled weekly baskets.
- Third-party ERP / EPOS two-way real-time sync (MVP uses Admin Portal + CSV import/export; EPOS integration can be added via adapter later).
- Multi-store / dark-store inventory routing.
- Social login (Sign in with Apple / Google) if email+password + Stripe Express checkout suffices for Week 8 launch (can be fast-followed in Week 9–10, though Sign in with Apple is required by App Store Review *only* if third-party social login is offered).
- AI-powered personalized recommendations or semantic search (MVP uses PostgreSQL full-text search + trigram similarity `pg_trgm`).

---

## 6. Budget & Timeline Feasibility Assessment (€20k / 8 Weeks)

| Assessment Area | Rating | Analysis & Mitigation |
| :--- | :--- | :--- |
| **Overall Feasibility** | **Feasible with Strict Scope Discipline (Medium-High Risk)** | €20,000 (~300–450 engineering hours depending on blended rate, or ~1–2 senior full-stack engineers + 1 mobile/frontend engineer for 8 weeks) leaves **zero room for scope creep**, microservices, or bespoke infrastructure. |
| **Backend & DB** | **High Confidence** | Modular monolith in FastAPI + SQLAlchemy 2.x + PostgreSQL is the fastest path to production correctness and TDD velocity. |
| **Web + Admin** | **High Confidence** | Using Next.js with a shared component library (e.g., Tailwind + shadcn/ui) and generated OpenAPI TypeScript types avoids duplicating effort across Customer Web and Admin Portal. |
| **Mobile (Android + iOS)** | **Schedule Bottleneck** | Flutter accelerates cross-platform build, but Apple App Store & Google Play Store verification, Stripe Apple Pay entitlements, and store review cycles require submission by **Week 7** at the latest. |
| **Grocery Edge Cases** | **Complexity Driver** | Variable-weight pricing reconciliation and interactive customer substitution approval can easily consume 2+ weeks if over-engineered. MVP must adopt streamlined workflows (see [OPEN_QUESTIONS.md](./OPEN_QUESTIONS.md)). |

**Key Architectural Recommendation for Budget Protection**:
1. Deploy **1 modular monolith container** (+ 1 lightweight background worker process using the same codebase) on managed AWS services (ECS Fargate or EC2 + managed RDS PostgreSQL + S3/CloudFront for images).
2. Auto-generate TypeScript and Dart API models/clients from FastAPI's OpenAPI specification to eliminate manual DTO drift across 4 client codebases.
3. Defer EPOS hardware integration and driver GPS tracking to Phase 2; design clean CSV import/export and status endpoints now.
