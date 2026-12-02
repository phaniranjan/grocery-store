import pytest
from app.config import Settings
from app.core.database import Base, create_db_engine, create_session_factory


@pytest.mark.unit
def test_base_metadata_enforces_deterministic_naming_convention() -> None:
    convention = Base.metadata.naming_convention

    assert set(convention.keys()) >= {"ix", "uq", "ck", "fk", "pk"}
    assert str(convention["pk"]).startswith("pk_")
    assert str(convention["fk"]).startswith("fk_")
    assert str(convention["uq"]).startswith("uq_")
    assert str(convention["ix"]).startswith("ix_")
    assert str(convention["ck"]).startswith("ck_")


@pytest.mark.unit
async def test_session_factory_configures_expire_on_commit_false() -> None:
    settings = Settings(
        app_env="test",
        database_url="postgresql+asyncpg://grocery_user:grocery_test_password@localhost:5432/grocery_store_test",
    )
    engine = create_db_engine(settings)
    try:
        session_factory = create_session_factory(engine)
        assert session_factory.kw.get("expire_on_commit") is False
        assert session_factory.kw.get("autoflush") is False
    finally:
        await engine.dispose()
