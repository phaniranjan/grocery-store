import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
_COMPOSE_VAR_RE = re.compile(r"\$\{([A-Z0-9_]+):-([^}]*)\}")


def _interpolate_compose_value(template: str, env: dict[str, str]) -> str:
    """Resolve Docker Compose `${VAR:-default}` substitutions for unit tests."""

    def _replace(match: re.Match[str]) -> str:
        var_name, default = match.group(1), match.group(2)
        value = env.get(var_name)
        return value if value else default

    return _COMPOSE_VAR_RE.sub(_replace, template)


@pytest.mark.unit
def test_docker_compose_defines_postgres_16_localhost_binding_and_healthcheck() -> None:
    compose_path = REPO_ROOT / "docker-compose.yml"
    assert compose_path.is_file()

    data = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    postgres = data["services"]["postgres"]
    backend = data["services"]["backend"]
    worker = data["services"]["worker"]

    assert "container_name" not in postgres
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
    assert backend["depends_on"] == {"postgres": {"condition": "service_healthy"}}
    assert "@postgres:5432/" in backend["environment"]["DATABASE_URL"]
    assert "@postgres:5432/" in worker["environment"]["DATABASE_URL"]


@pytest.mark.unit
def test_docker_compose_postgres_port_configurability_and_no_hardcoded_postgres_name() -> None:
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    port_spec = compose["services"]["postgres"]["ports"][0]

    assert _interpolate_compose_value(port_spec, {}) == "127.0.0.1:5432:5432"
    assert _interpolate_compose_value(port_spec, {"POSTGRES_PORT": ""}) == "127.0.0.1:5432:5432"
    assert _interpolate_compose_value(port_spec, {"POSTGRES_PORT": "5433"}) == "127.0.0.1:5433:5432"

    for rel_path in (
        "scripts/setup.ps1",
        "scripts/start.ps1",
        "scripts/stop.ps1",
        "scripts/lib/common.ps1",
        "README.md",
    ):
        text = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
        assert "grocery-postgres" not in text

    common_ps1 = (REPO_ROOT / "scripts/lib/common.ps1").read_text(encoding="utf-8")
    assert "compose ps -q postgres" in common_ps1


@pytest.mark.unit
def test_backend_ci_workflow_runs_quality_gates_and_postgres_16() -> None:
    ci_path = REPO_ROOT / ".github" / "workflows" / "backend-ci.yml"
    assert ci_path.is_file()

    workflow = yaml.safe_load(ci_path.read_text(encoding="utf-8"))
    job = workflow["jobs"]["quality-and-tests"]
    postgres_service = job["services"]["postgres"]
    step_runs = "\n".join(str(step.get("run", "")) for step in job["steps"])

    assert postgres_service["image"] == "postgres:16-alpine"
    assert "ruff check ." in step_runs
    assert "ruff format --check ." in step_runs
    assert "mypy app tests alembic" in step_runs
    assert "pytest" in step_runs
    assert "alembic upgrade head" in step_runs
    assert "alembic downgrade base" in step_runs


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
        "DATABASE_URL=postgresql+asyncpg://",
        "JWT_SECRET_KEY=",
        "OUTBOX_ENCRYPTION_KEY=",
    ):
        assert key in env_example
