"""Deterministic risk-based CI test selector for pull requests and scheduled runs."""

from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

REPO_ROOT = Path(__file__).resolve().parents[2]

ALL_L2_TARGET = "tests/integration"

SAFE_L2_TARGET_RE = re.compile(r"^tests/integration(?:/test_[A-Za-z0-9_]+\.py)?$")
SAFE_L3_SPEC_RE = re.compile(r"^specs/[A-Za-z0-9_.-]+\.spec\.ts$")
SAFE_DISPLAY_RE = re.compile(r"[^A-Za-z0-9_./:-]+")

AUTH_L2 = (
    "tests/integration/test_auth_postgres.py",
    "tests/integration/test_customers_postgres.py",
    "tests/integration/test_uow_postgres.py",
)
AUTH_L3 = (
    "specs/smoke.spec.ts",
    "specs/admin-foundation-rbac.spec.ts",
    "specs/customer-journey-gaps.spec.ts",
    "specs/customer-journey-recovery.spec.ts",
)

FINANCIAL_L2 = (
    "tests/integration/test_checkout_postgres.py",
    "tests/integration/test_payments_postgres.py",
    "tests/integration/test_pricing_vat_postgres.py",
    "tests/integration/test_promotions_postgres.py",
    "tests/integration/test_cart_postgres.py",
    "tests/integration/test_orders_postgres.py",
    "tests/integration/test_inventory_postgres.py",
    "tests/integration/test_admin_refunds_postgres.py",
    "tests/integration/test_reconciliation_postgres.py",
    "tests/integration/test_outbox_postgres.py",
    "tests/integration/test_admin_reporting_postgres.py",
)
FINANCIAL_L3 = (
    "specs/smoke.spec.ts",
    "specs/checkout-collection-and-orders.spec.ts",
    "specs/checkout-conflicts.spec.ts",
    "specs/checkout-delivery-and-promo.spec.ts",
    "specs/checkout-duplicate-submission.spec.ts",
    "specs/payment-3ds-recovery.stripe.spec.ts",
    "specs/payment-retry.stripe.spec.ts",
    "specs/payment-timeout-recovery.stripe.spec.ts",
    "specs/financial-ledger-and-valuation.spec.ts",
    "specs/financial-refund-recovery-and-reconciliation.stripe.spec.ts",
    "specs/customer-journey-recovery.spec.ts",
)

ORDERS_REPORTING_L2 = (
    "tests/integration/test_orders_postgres.py",
    "tests/integration/test_admin_refunds_postgres.py",
    "tests/integration/test_reconciliation_postgres.py",
    "tests/integration/test_payments_postgres.py",
    "tests/integration/test_admin_reporting_postgres.py",
    "tests/integration/test_outbox_postgres.py",
    "tests/integration/test_delivery_postgres.py",
    "tests/integration/test_collection_postgres.py",
    "tests/integration/test_inventory_postgres.py",
)
ORDERS_REPORTING_L3 = (
    "specs/smoke.spec.ts",
    "specs/admin-orders-fulfilment.spec.ts",
    "specs/fulfilment-delivery-lifecycle.spec.ts",
    "specs/fulfilment-collection-lifecycle.spec.ts",
    "specs/financial-ledger-and-valuation.spec.ts",
    "specs/financial-refund-recovery-and-reconciliation.stripe.spec.ts",
    "specs/admin-reports-visibility.spec.ts",
)

INVENTORY_PURCHASING_L2 = (
    "tests/integration/test_inventory_postgres.py",
    "tests/integration/test_purchasing_postgres.py",
    "tests/integration/test_checkout_postgres.py",
    "tests/integration/test_orders_postgres.py",
    "tests/integration/test_admin_reporting_postgres.py",
)
INVENTORY_PURCHASING_L3 = (
    "specs/smoke.spec.ts",
    "specs/admin-inventory-operations.spec.ts",
    "specs/admin-purchasing-receiving.spec.ts",
    "specs/financial-ledger-and-valuation.spec.ts",
    "specs/checkout-conflicts.spec.ts",
)

FULFILMENT_SLOTS_L2 = (
    "tests/integration/test_delivery_postgres.py",
    "tests/integration/test_collection_postgres.py",
    "tests/integration/test_slots_postgres.py",
    "tests/integration/test_orders_postgres.py",
    "tests/integration/test_checkout_postgres.py",
    "tests/integration/test_outbox_postgres.py",
)
FULFILMENT_SLOTS_L3 = (
    "specs/smoke.spec.ts",
    "specs/admin-orders-fulfilment.spec.ts",
    "specs/fulfilment-delivery-lifecycle.spec.ts",
    "specs/fulfilment-collection-lifecycle.spec.ts",
    "specs/checkout-collection-and-orders.spec.ts",
    "specs/checkout-delivery-and-promo.spec.ts",
)

CATALOGUE_MEDIA_L2 = (
    "tests/integration/test_catalogue_postgres.py",
    "tests/integration/test_catalogue_enrichment_postgres.py",
    "tests/integration/test_catalogue_media_lifecycle_postgres.py",
    "tests/integration/test_pricing_vat_postgres.py",
    "tests/integration/test_inventory_postgres.py",
)
CATALOGUE_MEDIA_L3 = (
    "specs/smoke.spec.ts",
    "specs/admin-catalogue-vat-media.spec.ts",
    "specs/admin-catalogue-enrichment.spec.ts",
    "specs/customer-journey-gaps.spec.ts",
)

ENGAGEMENT_NOTIFICATIONS_L2 = (
    "tests/integration/test_notifications_engagement_postgres.py",
    "tests/integration/test_outbox_postgres.py",
    "tests/integration/test_customers_postgres.py",
)
ENGAGEMENT_NOTIFICATIONS_L3 = (
    "specs/smoke.spec.ts",
    "specs/notifications-engagement.spec.ts",
    "specs/admin-foundation-rbac.spec.ts",
)

FULL_ESCALATION_PREFIXES = (
    "backend/app/core/",
    "backend/app/db/",
    "backend/alembic/",
    "backend/scripts/",
    "web/src/lib/api/",
    "e2e/fixtures/",
    "e2e/mocks/",
    "e2e/scripts/",
    "scripts/",
    ".github/workflows/",
)

FULL_ESCALATION_FILES = {
    "backend/alembic.ini",
    "backend/pyproject.toml",
    "backend/app/main.py",
    "backend/app/api/dependencies.py",
    "backend/app/api/error_handlers.py",
    "backend/app/api/router.py",
    "backend/app/api/__init__.py",
    "backend/app/__init__.py",
    "backend/tests/conftest.py",
    "web/package.json",
    "web/package-lock.json",
    "web/tsconfig.json",
    "web/src/lib/env.ts",
    "web/src/app/layout.tsx",
    "e2e/package.json",
    "e2e/package-lock.json",
    "e2e/playwright.config.ts",
    "e2e/global-setup.ts",
    "e2e/tsconfig.json",
    "docker-compose.yml",
    "docker-compose.staging.yml",
    "backend/Dockerfile",
    "web/Dockerfile",
}


@dataclass(frozen=True)
class CiPlan:
    """Structured L1-L3 execution plan emitted for GitHub Actions."""

    run_l1_backend: bool
    run_l1_web: bool
    run_l1_openapi: bool
    run_l2_integration: bool
    l2_full: bool
    l2_pytest_targets: tuple[str, ...]
    run_alembic_cycle: bool
    run_l3_e2e: bool
    l3_full: bool
    l3_e2e_specs: tuple[str, ...]
    l3_shard_count: int
    l3_shards_json: str
    reason: str

    def to_github_outputs(self) -> dict[str, str]:
        return {
            "run_l1_backend": "true" if self.run_l1_backend else "false",
            "run_l1_web": "true" if self.run_l1_web else "false",
            "run_l1_openapi": "true" if self.run_l1_openapi else "false",
            "run_l2_integration": "true" if self.run_l2_integration else "false",
            "l2_full": "true" if self.l2_full else "false",
            "l2_pytest_targets_json": json.dumps(
                list(self.l2_pytest_targets), separators=(",", ":")
            ),
            "run_alembic_cycle": "true" if self.run_alembic_cycle else "false",
            "run_l3_e2e": "true" if self.run_l3_e2e else "false",
            "l3_full": "true" if self.l3_full else "false",
            "l3_e2e_specs_json": json.dumps(
                list(self.l3_e2e_specs), separators=(",", ":")
            ),
            "l3_shard_count": str(self.l3_shard_count),
            "l3_shards_json": self.l3_shards_json,
            "reason": self.reason,
        }


def _normalize_path(raw: str) -> str:
    norm = posixpath.normpath(raw.strip().replace("\\", "/"))
    while norm.startswith("./"):
        norm = norm[2:]
    return "" if norm == "." else norm


def _safe_display_token(raw: str) -> str:
    cleaned = SAFE_DISPLAY_RE.sub("_", raw).strip("_")
    return cleaned[:120] if cleaned else "path"


def _is_valid_l2_target(rel: str) -> bool:
    return bool(SAFE_L2_TARGET_RE.fullmatch(rel)) and ".." not in rel


def _is_valid_l3_spec(rel: str) -> bool:
    return bool(SAFE_L3_SPEC_RE.fullmatch(rel)) and ".." not in rel


def _is_docs_only_file(path: str) -> bool:
    if (
        path.startswith("scripts/")
        or path.startswith(".github/")
        or "\n" in path
        or "\r" in path
    ):
        return False
    return path.endswith(".md") or path in {"LICENSE", ".gitignore", ".editorconfig"}


def _needs_openapi_check(path: str) -> bool:
    return (
        path.startswith("backend/app/")
        or path == "scripts/export_openapi.py"
        or path == "scripts/generate-clients.sh"
        or path == "web/scripts/generate-api.mjs"
        or path.startswith("web/src/lib/api/generated/")
        or path.startswith(".github/workflows/")
    )


def _needs_full_escalation(path: str) -> bool:
    if "\n" in path or "\r" in path or "\x00" in path or ".." in path.split("/"):
        return True
    if path in FULL_ESCALATION_FILES:
        return True
    if path.startswith("web/next.config.") or path.startswith("web/vitest."):
        return True
    return any(path.startswith(prefix) for prefix in FULL_ESCALATION_PREFIXES)


def _match_domain(path: str) -> tuple[set[str], set[str], list[str], bool]:
    """Return (l2_tests, l3_specs, matched_domains, matched_known_rule)."""
    l2: set[str] = set()
    l3: set[str] = set()
    domains: list[str] = []

    if (
        path.startswith("backend/app/modules/auth/")
        or path.startswith("backend/app/modules/customers/")
        or path.startswith("backend/app/modules/audit/")
        or path in {"backend/app/api/v1/auth.py", "backend/app/api/v1/customers.py"}
        or path.startswith("web/src/lib/auth/")
        or path.startswith("web/src/lib/customer-auth/")
        or path.startswith("web/src/lib/customers/")
        or path == "web/src/middleware.ts"
        or path.startswith("web/src/app/api/auth/")
        or path.startswith("web/src/app/api/customer/")
        or path.startswith("web/src/app/(admin)/admin/login/")
        or path.startswith("web/src/app/(admin)/admin/staff/")
        or path.startswith("web/src/components/admin/admin-")
        or path == "web/src/app/(admin)/layout.tsx"
        or path.startswith("web/src/app/(storefront)/account/")
    ):
        l2.update(AUTH_L2)
        l3.update(AUTH_L3)
        domains.append("auth_rbac")

    if (
        path.startswith("backend/app/modules/checkout/")
        or path.startswith("backend/app/modules/payments/")
        or path.startswith("backend/app/modules/pricing_vat/")
        or path.startswith("backend/app/modules/promotions/")
        or path.startswith("backend/app/modules/cart/")
        or path
        in {
            "backend/app/api/v1/checkout.py",
            "backend/app/api/v1/webhooks.py",
            "backend/app/api/v1/promotions.py",
            "backend/app/api/v1/cart.py",
            "backend/app/api/v1/pricing_vat.py",
        }
        or path.startswith("web/src/lib/checkout/")
        or path.startswith("web/src/lib/cart/")
        or path.startswith("web/src/app/api/checkout/")
        or path.startswith("web/src/app/api/cart/")
        or path.startswith("web/src/app/(storefront)/cart/")
        or path.startswith("web/src/app/(storefront)/checkout/")
        or path.startswith("web/src/components/storefront/checkout")
        or path.startswith("web/src/components/storefront/cart")
    ):
        l2.update(FINANCIAL_L2)
        l3.update(FINANCIAL_L3)
        domains.append("financial_checkout")

    if (
        path.startswith("backend/app/modules/notifications/")
        or path == "backend/app/api/v1/notifications.py"
        or path.startswith("web/src/lib/notifications/")
        or path.startswith("web/src/app/api/notifications/")
        or path.startswith("web/src/app/api/admin/notifications/")
        or path.startswith("web/src/app/(storefront)/account/notifications/")
        or path.startswith("web/src/app/(admin)/admin/notifications/")
        or path == "web/src/components/storefront/account-notifications-workspace.tsx"
        or path.startswith("web/src/components/admin/notifications/")
    ):
        l2.update(ENGAGEMENT_NOTIFICATIONS_L2)
        l3.update(ENGAGEMENT_NOTIFICATIONS_L3)
        domains.append("engagement_notifications")

    if (
        path.startswith("backend/app/modules/orders/")
        or path.startswith("backend/app/modules/notifications/")
        or path.startswith("backend/app/modules/admin_reporting/")
        or path
        in {
            "backend/app/api/v1/orders.py",
            "backend/app/api/v1/admin_refunds.py",
            "backend/app/api/v1/admin_reporting.py",
            "backend/app/api/v1/notifications.py",
        }
        or path.startswith("web/src/lib/orders/")
        or path.startswith("web/src/lib/ops/")
        or path.startswith("web/src/lib/reports/")
        or path.startswith("web/src/app/api/orders/")
        or path.startswith("web/src/app/api/admin/orders/")
        or path.startswith("web/src/app/api/admin/reports/")
        or path.startswith("web/src/components/admin/orders/")
        or path.startswith("web/src/components/admin/reports/")
        or path.startswith("web/src/components/storefront/order")
        or path.startswith("web/src/app/(admin)/admin/orders/")
        or path.startswith("web/src/app/(admin)/admin/reports/")
        or path.startswith("web/src/app/(admin)/admin/refunds/")
        or path.startswith("web/src/app/(storefront)/orders/")
    ):
        l2.update(ORDERS_REPORTING_L2)
        l3.update(ORDERS_REPORTING_L3)
        domains.append("orders_reporting")

    if (
        path.startswith("backend/app/modules/inventory/")
        or path.startswith("backend/app/modules/purchasing/")
        or path
        in {"backend/app/api/v1/inventory.py", "backend/app/api/v1/purchasing.py"}
        or path.startswith("web/src/lib/inventory/")
        or path.startswith("web/src/lib/purchasing/")
        or path.startswith("web/src/app/api/admin/inventory/")
        or path.startswith("web/src/app/api/admin/purchasing/")
        or path.startswith("web/src/components/admin/inventory/")
        or path.startswith("web/src/components/admin/purchasing/")
        or path.startswith("web/src/app/(admin)/admin/inventory/")
        or path.startswith("web/src/app/(admin)/admin/purchasing/")
    ):
        l2.update(INVENTORY_PURCHASING_L2)
        l3.update(INVENTORY_PURCHASING_L3)
        domains.append("inventory_purchasing")

    if (
        path.startswith("backend/app/modules/delivery/")
        or path.startswith("backend/app/modules/collection/")
        or path.startswith("backend/app/modules/slots/")
        or path
        in {
            "backend/app/api/v1/deliveries.py",
            "backend/app/api/v1/collections.py",
            "backend/app/api/v1/slots.py",
        }
        or path.startswith("web/src/lib/slots/")
        or path.startswith("web/src/app/api/slots/")
        or path.startswith("web/src/app/api/admin/fulfilment/")
        or path.startswith("web/src/components/admin/fulfilment/")
        or path.startswith("web/src/components/admin/ops/")
        or path.startswith("web/src/app/(admin)/admin/fulfilment/")
    ):
        l2.update(FULFILMENT_SLOTS_L2)
        l3.update(FULFILMENT_SLOTS_L3)
        domains.append("fulfilment_slots")

    if (
        path.startswith("backend/app/modules/catalogue/")
        or path in {"backend/app/api/v1/catalogue.py", "backend/app/api/v1/media.py"}
        or path.startswith("web/src/lib/catalogue/")
        or path.startswith("web/src/lib/admin-catalogue/")
        or path.startswith("web/src/app/api/catalogue/")
        or path.startswith("web/src/app/api/media/")
        or path.startswith("web/src/app/api/admin/catalogue/")
        or path.startswith("web/src/app/api/admin/tax-categories/")
        or path.startswith("web/src/components/admin/catalogue/")
        or path.startswith("web/src/components/storefront/catalogue")
        or path.startswith("web/src/components/storefront/product")
        or path.startswith("web/src/app/(admin)/admin/catalogue/")
        or path.startswith("web/src/app/(storefront)/catalogue/")
        or path.startswith("web/src/app/(storefront)/products/")
    ):
        l2.update(CATALOGUE_MEDIA_L2)
        l3.update(CATALOGUE_MEDIA_L3)
        domains.append("catalogue_media")

    if domains:
        return l2, l3, domains, True

    # Direct integration test edit: strictly validate filename before accepting.
    if path.startswith("backend/tests/integration/"):
        candidate = path.removeprefix("backend/")
        if _is_valid_l2_target(candidate):
            l2.add(candidate)
            return l2, l3, ["direct_integration_test"], True
        return l2, l3, [], False

    # Fast unit/API backend tests: L1 runs all unit+api tests cleanly without needing L2/L3.
    if path.startswith("backend/tests/unit/") or path.startswith("backend/tests/api/"):
        return l2, l3, ["backend_unit_api_test"], True

    # Direct E2E spec edit: strictly validate filename before accepting.
    if path.startswith("e2e/specs/"):
        candidate = path.removeprefix("e2e/")
        if _is_valid_l3_spec(candidate):
            l3.add("specs/smoke.spec.ts")
            l3.add(candidate)
            return l2, l3, ["direct_e2e_spec"], True
        return l2, l3, [], False

    # Frontend Vitest unit/BFF test edits: L1 already executes all Vitest suites.
    if path.startswith("web/tests/") or path == "web/scripts/generate-api.mjs":
        return l2, l3, ["web_tests"], True

    # Presentational storefront/admin shell/styling files: covered by L1 + smoke (+ admin RBAC).
    if (
        path.startswith("web/src/components/ui/")
        or path.startswith("web/src/components/layout/")
        or path.startswith("web/src/components/storefront/")
        or path.startswith("web/public/")
        or path
        in {
            "web/src/app/globals.css",
            "web/src/lib/cn.ts",
            "web/src/app/(storefront)/layout.tsx",
            "web/src/app/(storefront)/page.tsx",
            "web/src/app/(admin)/admin/page.tsx",
            "web/src/app/(admin)/admin/promotions/page.tsx",
            "web/src/app/(admin)/admin/settings/page.tsx",
            "web/src/app/api/health/route.ts",
        }
    ):
        l3.add("specs/smoke.spec.ts")
        if "/admin/" in path:
            l3.add("specs/admin-foundation-rbac.spec.ts")
        return l2, l3, ["ui_presentational"], True

    if path in {"backend/app/api/v1/__init__.py"} or path.startswith(
        "web/src/lib/api/generated/"
    ):
        return l2, l3, ["api_surface"], True

    return l2, l3, [], False


def _make_shards_json(shard_count: int) -> str:
    # Keep a non-empty valid matrix placeholder when L3 is disabled by job `if:` guard.
    effective = max(1, shard_count)
    shards = [{"shard": idx, "total": effective} for idx in range(1, effective + 1)]
    return json.dumps(shards, separators=(",", ":"))


def build_plan(changed_files: Iterable[str], *, force_full: bool = False) -> CiPlan:
    """Compute a fail-safe L1-L3 test selection plan from changed repository paths."""
    normalized = sorted({_normalize_path(p) for p in changed_files if p and p.strip()})

    if force_full or not normalized:
        reason = (
            "forced full regression"
            if force_full
            else "no changed-file list available (fail-closed)"
        )
        return CiPlan(
            run_l1_backend=True,
            run_l1_web=True,
            run_l1_openapi=True,
            run_l2_integration=True,
            l2_full=True,
            l2_pytest_targets=(ALL_L2_TARGET,),
            run_alembic_cycle=True,
            run_l3_e2e=True,
            l3_full=True,
            l3_e2e_specs=(),
            l3_shard_count=2,
            l3_shards_json=_make_shards_json(2),
            reason=reason,
        )

    if all(_is_docs_only_file(p) for p in normalized):
        return CiPlan(
            run_l1_backend=False,
            run_l1_web=False,
            run_l1_openapi=False,
            run_l2_integration=False,
            l2_full=False,
            l2_pytest_targets=(),
            run_alembic_cycle=False,
            run_l3_e2e=False,
            l3_full=False,
            l3_e2e_specs=(),
            l3_shard_count=0,
            l3_shards_json=_make_shards_json(0),
            reason="docs-only change",
        )

    run_l1_openapi = any(_needs_openapi_check(p) for p in normalized)
    run_alembic_cycle = any(
        p.startswith("backend/alembic/")
        or p == "backend/alembic.ini"
        or p.endswith("/models.py")
        for p in normalized
    )

    escalated_paths = [p for p in normalized if _needs_full_escalation(p)]
    if escalated_paths:
        safe_escalated = _safe_display_token(escalated_paths[0])
        return CiPlan(
            run_l1_backend=True,
            run_l1_web=True,
            run_l1_openapi=True,
            run_l2_integration=True,
            l2_full=True,
            l2_pytest_targets=(ALL_L2_TARGET,),
            run_alembic_cycle=True,
            run_l3_e2e=True,
            l3_full=True,
            l3_e2e_specs=(),
            l3_shard_count=2,
            l3_shards_json=_make_shards_json(2),
            reason=f"full escalation due to shared/infra path ({safe_escalated})",
        )

    l2_targets: set[str] = set()
    l3_specs: set[str] = set()
    domains: set[str] = set()
    unknown_paths: list[str] = []

    for path in normalized:
        if _is_docs_only_file(path):
            continue
        item_l2, item_l3, item_domains, matched = _match_domain(path)
        l2_targets.update(item_l2)
        l3_specs.update(item_l3)
        domains.update(item_domains)
        if not matched:
            unknown_paths.append(path)

    if unknown_paths:
        safe_unknown = _safe_display_token(unknown_paths[0])
        return CiPlan(
            run_l1_backend=True,
            run_l1_web=True,
            run_l1_openapi=True,
            run_l2_integration=True,
            l2_full=True,
            l2_pytest_targets=(ALL_L2_TARGET,),
            run_alembic_cycle=True,
            run_l3_e2e=True,
            l3_full=True,
            l3_e2e_specs=(),
            l3_shard_count=2,
            l3_shards_json=_make_shards_json(2),
            reason=f"fail-closed full escalation for unmapped path ({safe_unknown})",
        )

    if run_alembic_cycle:
        l2_targets.add("tests/integration/test_alembic_migrations.py")

    sorted_l2 = tuple(sorted(t for t in l2_targets if _is_valid_l2_target(t)))
    sorted_l3 = tuple(sorted(s for s in l3_specs if _is_valid_l3_spec(s)))

    run_l2 = len(sorted_l2) > 0
    run_l3 = len(sorted_l3) > 0
    shard_count = 0 if not run_l3 else (2 if len(sorted_l3) > 5 else 1)

    domain_label = ", ".join(sorted(domains)) if domains else "targeted"
    return CiPlan(
        run_l1_backend=True,
        run_l1_web=True,
        run_l1_openapi=run_l1_openapi,
        run_l2_integration=run_l2,
        l2_full=False,
        l2_pytest_targets=sorted_l2,
        run_alembic_cycle=run_alembic_cycle,
        run_l3_e2e=run_l3,
        l3_full=False,
        l3_e2e_specs=sorted_l3,
        l3_shard_count=shard_count,
        l3_shards_json=_make_shards_json(shard_count),
        reason=f"change-aware domains: {domain_label}",
    )


def write_github_outputs(output_path: str | Path, outputs: dict[str, str]) -> None:
    """Safely serialize GitHub Actions step outputs using randomized heredoc delimiters."""
    with open(output_path, "a", encoding="utf-8") as fh:
        for key, value in outputs.items():
            delimiter = f"__CI_OUT_{uuid4().hex}__"
            fh.write(f"{key}<<{delimiter}\n{value}\n{delimiter}\n")


def _git_changed_files(base_sha: str, head_sha: str) -> list[str] | None:
    for args in (
        [
            "git",
            "-c",
            "core.quotePath=false",
            "diff",
            "-z",
            "--name-only",
            f"{base_sha}...{head_sha}",
        ],
        [
            "git",
            "-c",
            "core.quotePath=false",
            "diff",
            "-z",
            "--name-only",
            base_sha,
            head_sha,
        ],
    ):
        proc = subprocess.run(
            args,
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            return [entry for entry in proc.stdout.split("\0") if entry.strip()]
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Select risk-based CI targets.")
    parser.add_argument("--base-sha", default="")
    parser.add_argument("--head-sha", default="HEAD")
    parser.add_argument("--files", nargs="*", default=None)
    parser.add_argument("--force-full", action="store_true")
    parser.add_argument("--github-output", default=os.environ.get("GITHUB_OUTPUT", ""))
    args = parser.parse_args(argv)

    if args.force_full:
        plan = build_plan([], force_full=True)
    elif args.files is not None:
        plan = build_plan(args.files)
    elif args.base_sha:
        diff_files = _git_changed_files(args.base_sha, args.head_sha)
        plan = build_plan(
            diff_files or [], force_full=diff_files is None or len(diff_files) == 0
        )
    else:
        plan = build_plan([], force_full=True)

    outputs = plan.to_github_outputs()
    if args.github_output:
        write_github_outputs(args.github_output, outputs)

    print(json.dumps(outputs, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
