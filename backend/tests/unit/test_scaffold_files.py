from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.unit
def test_docker_compose_defines_postgres_16_localhost_binding_and_healthcheck() -> None:
    compose_path = REPO_ROOT / "docker-compose.yml"
    assert compose_path.is_file()

    data = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    postgres = data["services"]["postgres"]

    assert postgres["image"] == "postgres:16-alpine"
    assert postgres["ports"] == ["127.0.0.1:${POSTGRES_PORT:-5432}:5432"]
    assert "pg_isready" in str(postgres["healthcheck"]["test"])
    assert "postgres_data" in data["volumes"]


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
        "DATABASE_URL=postgresql+asyncpg://",
        "JWT_SECRET_KEY=",
        "OUTBOX_ENCRYPTION_KEY=",
    ):
        assert key in env_example
