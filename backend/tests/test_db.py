import pytest

from app.db import use_dev_database


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in ("DATABASE_URL", "DATABASE_URL_DEV", "DATABASE_URL_PROD", "RENDER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATABASE_URL_DEV", "postgresql://dev")
    monkeypatch.setenv("DATABASE_URL_PROD", "postgresql://prod")
    return monkeypatch


def test_locally_the_dev_database_is_used_never_prod(env: pytest.MonkeyPatch) -> None:
    import os

    use_dev_database()
    assert os.environ["DATABASE_URL"] == "postgresql://dev"


def test_a_set_database_url_wins(env: pytest.MonkeyPatch) -> None:
    import os

    env.setenv("DATABASE_URL", "postgresql://chosen")
    use_dev_database()
    assert os.environ["DATABASE_URL"] == "postgresql://chosen"


def test_on_render_only_its_own_database_url_counts(env: pytest.MonkeyPatch) -> None:
    import os

    env.setenv("RENDER", "true")
    use_dev_database()
    assert "DATABASE_URL" not in os.environ
