import pytest
from app.config import Settings
from scripts.seed_local_dev import main, seed_local_database


@pytest.mark.unit
@pytest.mark.parametrize("bad_env", ["test", "staging", "production"])
async def test_seed_local_database_rejects_non_local_environment(bad_env: str) -> None:
    kwargs: dict[str, object] = {"app_env": bad_env}
    if bad_env == "production":
        kwargs.update(
            {
                "app_debug": False,
                "database_url": "postgresql+asyncpg://prod_api:StrongProdSecret99@rds.eu-west-1.internal:5432/grocery_prod",
                "jwt_secret_key": "prod-only-cryptographically-random-secret-key-64bytes",
                "outbox_encryption_key": "prod-only-outbox-encryption-secret-key-64bytes",
            }
        )
    settings = Settings(**kwargs)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="APP_ENV='local'"):
        await seed_local_database(settings)


@pytest.mark.unit
def test_seed_local_dev_cli_parses_refresh_catalogue_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[bool] = []

    async def _fake_seed(settings: Settings, *, refresh_catalogue: bool = False) -> dict[str, int]:
        _ = settings
        captured.append(refresh_catalogue)
        return {"products_seeded": 6}

    monkeypatch.setattr("scripts.seed_local_dev.get_settings", lambda: Settings(app_env="local"))
    monkeypatch.setattr("scripts.seed_local_dev.seed_local_database", _fake_seed)

    main([])
    main(["--refresh-catalogue"])
    assert captured == [False, True]
