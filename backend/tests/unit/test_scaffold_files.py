import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
_COMPOSE_VAR_RE = re.compile(r"\$\{([A-Z0-9_]+):-([^{}]*)\}")


def _interpolate_compose_value(template: str, env: dict[str, str]) -> str:
    """Resolve Docker Compose `${VAR:-default}` (including nested defaults) for unit tests."""

    def _replace(match: re.Match[str]) -> str:
        var_name, default = match.group(1), match.group(2)
        value = env.get(var_name)
        return value if value else default

    current = template
    for _ in range(5):
        updated = _COMPOSE_VAR_RE.sub(_replace, current)
        if updated == current:
            break
        current = updated
    return current


@pytest.mark.unit
def test_docker_compose_defines_postgres_16_localhost_binding_and_healthcheck() -> None:
    compose_path = REPO_ROOT / "docker-compose.yml"
    assert compose_path.is_file()

    data = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    services = data["services"]
    for service_name, service_cfg in services.items():
        assert "container_name" not in service_cfg, (
            f"Compose service '{service_name}' must omit container_name for worktree isolation"
        )

    postgres = services["postgres"]
    backend = services["backend"]
    worker = services["worker"]
    web = services["web"]

    assert postgres["image"] == "postgres:16-alpine"
    assert postgres["restart"] == "unless-stopped"
    assert postgres["environment"] == {
        "POSTGRES_DB": "${POSTGRES_DB:-grocery_store}",
        "POSTGRES_USER": "${POSTGRES_USER:-grocery_user}",
        "POSTGRES_PASSWORD": "${POSTGRES_PASSWORD:-grocery_dev_password}",
    }
    assert postgres["ports"] == ["127.0.0.1:${POSTGRES_PORT:-5432}:5432"]
    assert postgres["volumes"] == ["postgres_data:/var/lib/postgresql/data"]
    assert "pg_isready" in str(postgres["healthcheck"]["test"])
    assert "postgres_data" in data["volumes"]
    assert "media_data" in data["volumes"]
    assert "minio_data" in data["volumes"]
    assert "media_data:/var/lib/grocery-store/media" in backend["volumes"]
    assert "media_data:/var/lib/grocery-store/media" in worker["volumes"]
    assert services["minio"]["profiles"] == ["s3"]

    # Internal container ports and Compose DNS remain invariant regardless of host port overrides
    assert backend["depends_on"] == {"postgres": {"condition": "service_healthy"}}
    assert backend["ports"] == ["127.0.0.1:${BACKEND_PORT:-8000}:8000"]
    assert "@postgres:5432/" in backend["environment"]["DATABASE_URL"]
    assert worker["depends_on"] == {"backend": {"condition": "service_healthy"}}
    assert "@postgres:5432/" in worker["environment"]["DATABASE_URL"]
    assert web["depends_on"] == {"backend": {"condition": "service_healthy"}}
    assert web["ports"] == ["127.0.0.1:${WEB_PORT:-3000}:3000"]
    assert web["environment"]["API_BASE_URL"] == "http://backend:8000"


@pytest.mark.unit
def test_docker_compose_multi_instance_port_configurability_and_script_isolation() -> None:
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]

    # Default ports
    assert _interpolate_compose_value(services["postgres"]["ports"][0], {}) == "127.0.0.1:5432:5432"
    assert _interpolate_compose_value(services["backend"]["ports"][0], {}) == "127.0.0.1:8000:8000"
    assert _interpolate_compose_value(services["web"]["ports"][0], {}) == "127.0.0.1:3000:3000"
    assert (
        _interpolate_compose_value(services["web"]["environment"]["NEXT_PUBLIC_API_BASE_URL"], {})
        == "http://localhost:8000"
    )
    assert (
        _interpolate_compose_value(services["web"]["environment"]["APP_ORIGIN"], {})
        == "http://localhost:3000"
    )

    # Custom second-worktree ports (5433 / 8001 / 3001) without changing internal service DNS
    wt2_env = {"POSTGRES_PORT": "5433", "BACKEND_PORT": "8001", "WEB_PORT": "3001"}
    assert (
        _interpolate_compose_value(services["postgres"]["ports"][0], wt2_env)
        == "127.0.0.1:5433:5432"
    )
    assert (
        _interpolate_compose_value(services["backend"]["ports"][0], wt2_env)
        == "127.0.0.1:8001:8000"
    )
    assert _interpolate_compose_value(services["web"]["ports"][0], wt2_env) == "127.0.0.1:3001:3000"
    assert (
        _interpolate_compose_value(
            services["web"]["environment"]["NEXT_PUBLIC_API_BASE_URL"], wt2_env
        )
        == "http://localhost:8001"
    )
    assert (
        _interpolate_compose_value(services["web"]["environment"]["APP_ORIGIN"], wt2_env)
        == "http://localhost:3001"
    )
    assert (
        _interpolate_compose_value(services["backend"]["environment"]["DATABASE_URL"], wt2_env)
        == "postgresql+asyncpg://grocery_user:grocery_dev_password@postgres:5432/grocery_store"
    )
    assert services["web"]["environment"]["API_BASE_URL"] == "http://backend:8000"

    for rel_path in (
        "scripts/doctor.ps1",
        "scripts/setup.ps1",
        "scripts/start.ps1",
        "scripts/stop.ps1",
        "scripts/lib/common.ps1",
        "README.md",
    ):
        text = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
        for legacy_name in (
            "grocery-postgres",
            "grocery-backend",
            "grocery-worker",
            "grocery-web",
        ):
            assert legacy_name not in text

    common_ps1 = (REPO_ROOT / "scripts/lib/common.ps1").read_text(encoding="utf-8")
    doctor_ps1 = (REPO_ROOT / "scripts/doctor.ps1").read_text(encoding="utf-8")
    setup_ps1 = (REPO_ROOT / "scripts/setup.ps1").read_text(encoding="utf-8")
    start_ps1 = (REPO_ROOT / "scripts/start.ps1").read_text(encoding="utf-8")
    stop_ps1 = (REPO_ROOT / "scripts/stop.ps1").read_text(encoding="utf-8")

    # Compose explicit project scoping across start/setup/stop
    assert "Get-WorktreeComposeArgs" in common_ps1
    assert '"-p", $ProjectName' in common_ps1
    assert "Get-WorktreeComposeArgs" in stop_ps1
    assert "-ProjectName $portsConfig.ComposeProjectName" in setup_ps1
    assert "-ProjectName $portsConfig.ComposeProjectName" in start_ps1

    # Fail-closed process ownership & verified startup failure cleanup
    assert "Stop-StartedWorktreeProcesses" in start_ps1
    assert "Stop-ProcessTreeById" not in start_ps1
    assert "Test-WorktreeProcessActive" in start_ps1
    assert "$portsConfig.BackendHealthUrl" in start_ps1
    assert "$portsConfig.WebDeepHealthUrl" in start_ps1
    assert "http://127.0.0.1:8000" not in start_ps1
    assert "http://localhost:3000" not in start_ps1
    assert "Stop-WorktreeProcessById" in stop_ps1

    # Fail closed in Test-WorktreeProcessActive (no executable-family fallback)
    assert '@("python", "python3", "node", "cmd")' not in common_ps1

    # Every Resolve-WorktreePorts caller treats DB port mismatches / errors as blocking
    for caller_text in (doctor_ps1, setup_ps1, start_ps1, stop_ps1):
        assert "Resolve-WorktreePorts" in caller_text
        assert "Errors.Count -gt 0" in caller_text


@pytest.mark.unit
def test_ci_workflows_define_risk_based_pr_gates_and_nightly_postgres_16() -> None:
    pr_path = REPO_ROOT / ".github" / "workflows" / "ci-pr.yml"
    nightly_path = REPO_ROOT / ".github" / "workflows" / "ci-nightly.yml"
    assert pr_path.is_file()
    assert nightly_path.is_file()

    pr_workflow = yaml.safe_load(pr_path.read_text(encoding="utf-8"))
    pr_jobs = pr_workflow["jobs"]
    assert "ci-l1-gate" in pr_jobs
    assert "ci-l2-gate" in pr_jobs
    assert "ci-l3-gate" in pr_jobs

    l1_backend_runs = "\n".join(str(s.get("run", "")) for s in pr_jobs["l1-backend"]["steps"])
    assert "ruff check ." in l1_backend_runs
    assert "ruff format --check ." in l1_backend_runs
    assert "mypy app tests alembic" in l1_backend_runs
    assert 'pytest -m "unit or api"' in l1_backend_runs

    l2_job = pr_jobs["l2-postgres-integration"]
    assert l2_job["services"]["postgres"]["image"] == "postgres:16-alpine"
    l2_runs = "\n".join(str(s.get("run", "")) for s in l2_job["steps"])
    assert '"pytest", "-m", "integration"' in l2_runs
    assert "alembic upgrade head" in l2_runs
    assert "alembic downgrade base" in l2_runs

    nightly_workflow = yaml.safe_load(nightly_path.read_text(encoding="utf-8"))
    nightly_jobs = nightly_workflow["jobs"]
    assert nightly_jobs["l4-backend"]["services"]["postgres"]["image"] == "postgres:16-alpine"
    l4_runs = "\n".join(str(s.get("run", "")) for s in nightly_jobs["l4-backend"]["steps"])
    assert "pytest" in l4_runs
    assert "alembic upgrade head" in l4_runs
    assert "alembic downgrade base" in l4_runs
    assert "l4-report" in nightly_jobs

    # Enforce no inline `${{ ... }}` expressions inside any workflow shell `run:` script.
    for wf_name, wf in (("ci-pr.yml", pr_workflow), ("ci-nightly.yml", nightly_workflow)):
        for job_id, job_cfg in wf["jobs"].items():
            for idx, step in enumerate(job_cfg.get("steps", [])):
                run_src = str(step.get("run", ""))
                assert "${{" not in run_src, (
                    f"{wf_name} {job_id} step #{idx} must pass expressions via env:, "
                    "not inline in run:"
                )


@pytest.mark.unit
def test_env_example_declares_required_postgres_settings() -> None:
    env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")

    for key in (
        "APP_NAME=",
        "APP_ENV=",
        "LOG_LEVEL=",
        "POSTGRES_DB=",
        "POSTGRES_USER=",
        "POSTGRES_PASSWORD=",
        "POSTGRES_PORT=5432",
        "BACKEND_PORT=8000",
        "WEB_PORT=3000",
        "DATABASE_URL=postgresql+asyncpg://",
        "JWT_SECRET_KEY=",
        "OUTBOX_ENCRYPTION_KEY=",
        "MEDIA_STORAGE_BACKEND=local",
        "MEDIA_S3_BUCKET=",
        "CORS_ALLOWED_ORIGINS=",
        "TRUSTED_HOSTS=",
    ):
        assert key in env_example

    web_env_example = (REPO_ROOT / "web" / ".env.example").read_text(encoding="utf-8")
    for web_key in (
        "NEXT_PUBLIC_API_BASE_URL=http://localhost:8000",
        "API_BASE_URL=http://127.0.0.1:8000",
        "APP_ORIGIN=http://localhost:3000",
    ):
        assert web_key in web_env_example
