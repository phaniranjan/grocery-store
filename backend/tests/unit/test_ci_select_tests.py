from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SELECTOR_PATH = REPO_ROOT / "scripts" / "ci" / "select_tests.py"

_spec = importlib.util.spec_from_file_location("ci_select_tests", SELECTOR_PATH)
assert _spec is not None and _spec.loader is not None
select_tests = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = select_tests
_spec.loader.exec_module(select_tests)


@pytest.mark.unit
def test_ci_selector_references_existing_integration_and_e2e_files() -> None:
    backend_dir = REPO_ROOT / "backend"
    e2e_dir = REPO_ROOT / "e2e"

    for group in (
        select_tests.AUTH_L2,
        select_tests.FINANCIAL_L2,
        select_tests.ORDERS_REPORTING_L2,
        select_tests.INVENTORY_PURCHASING_L2,
        select_tests.FULFILMENT_SLOTS_L2,
        select_tests.CATALOGUE_MEDIA_L2,
    ):
        for rel in group:
            assert (backend_dir / rel).is_file(), f"Missing L2 target {rel}"

    for group in (
        select_tests.AUTH_L3,
        select_tests.FINANCIAL_L3,
        select_tests.ORDERS_REPORTING_L3,
        select_tests.INVENTORY_PURCHASING_L3,
        select_tests.FULFILMENT_SLOTS_L3,
        select_tests.CATALOGUE_MEDIA_L3,
    ):
        for rel in group:
            assert (e2e_dir / rel).is_file(), f"Missing L3 spec {rel}"


@pytest.mark.unit
def test_ci_selector_docs_only_and_gitignore_normalization() -> None:
    plan = select_tests.build_plan(["./.gitignore", "README.md", "docs/SYSTEM_ARCHITECTURE.md"])
    assert plan.run_l1_backend is False
    assert plan.run_l1_web is False
    assert plan.run_l1_openapi is False
    assert plan.run_l2_integration is False
    assert plan.run_l3_e2e is False
    assert plan.l3_shard_count == 0

    wf_plan = select_tests.build_plan(["./.github/workflows/ci-pr.yml"])
    assert wf_plan.l2_full is True
    assert wf_plan.l3_full is True
    assert ".github/workflows/ci-pr.yml" in wf_plan.reason


@pytest.mark.unit
def test_ci_selector_escalates_fail_closed_on_shared_infra_and_unknown_files() -> None:
    for path in (
        "backend/alembic/versions/0010_next.py",
        "backend/app/core/security.py",
        "e2e/fixtures/ops.fixture.ts",
        "unknown/new_top_level_file.txt",
    ):
        plan = select_tests.build_plan([path])
        assert plan.l2_full is True, path
        assert plan.l3_full is True, path
        assert plan.l3_shard_count == 2, path
        assert plan.run_alembic_cycle is True, path
        assert plan.run_l1_openapi is True, path


@pytest.mark.unit
def test_ci_selector_blocks_shell_metacharacters_and_newlines_in_outputs(tmp_path: Path) -> None:
    malicious_paths = [
        "e2e/specs/$(touch pwn).spec.ts",
        "backend/tests/integration/test_x;id;.py",
        "e2e/specs/evil\nrun_l1_backend=false.spec.ts",
    ]
    for path in malicious_paths:
        plan = select_tests.build_plan([path])
        assert plan.l2_full is True
        assert plan.l3_full is True
        assert plan.l2_pytest_targets == ("tests/integration",)
        assert plan.l3_e2e_specs == ()

        outputs = plan.to_github_outputs()
        assert "\n" not in outputs["reason"]
        assert "$(" not in outputs["reason"]
        assert ";" not in outputs["reason"]

    out_file = tmp_path / "github_output.txt"
    sample = select_tests.build_plan(["e2e/specs/evil\nrun_l1_backend=false.spec.ts"])
    select_tests.write_github_outputs(out_file, sample.to_github_outputs())
    raw_lines = out_file.read_text(encoding="utf-8").splitlines()
    # Every key must be written with a <<__CI_OUT_...__ heredoc delimiter
    assert not any(line == "run_l1_backend=false" for line in raw_lines)
    assert any(line.startswith("reason<<__CI_OUT_") for line in raw_lines)


@pytest.mark.unit
def test_ci_selector_enforces_critical_domain_mappings_and_model_migrations() -> None:
    orders_plan = select_tests.build_plan(["backend/app/modules/orders/models.py"])
    assert orders_plan.run_l1_openapi is True
    assert orders_plan.run_alembic_cycle is True
    assert "tests/integration/test_alembic_migrations.py" in orders_plan.l2_pytest_targets
    assert "tests/integration/test_orders_postgres.py" in orders_plan.l2_pytest_targets
    assert "specs/admin-orders-fulfilment.spec.ts" in orders_plan.l3_e2e_specs
    assert "specs/smoke.spec.ts" in orders_plan.l3_e2e_specs

    ui_only = select_tests.build_plan(["web/src/components/ui/button.tsx"])
    assert ui_only.run_l1_web is True
    assert ui_only.run_l1_openapi is False
    assert ui_only.run_l2_integration is False
    assert ui_only.run_l3_e2e is True
    assert ui_only.l3_e2e_specs == ("specs/smoke.spec.ts",)
    assert ui_only.l3_shard_count == 1
