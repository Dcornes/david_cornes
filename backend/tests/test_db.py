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


def test_a_pooled_connection_commits_rolls_back_on_errors_and_goes_back_to_the_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.pool import QueuePool

    from app import db

    engine = create_engine("sqlite://", poolclass=QueuePool, pool_size=1, max_overflow=0)
    monkeypatch.setattr(db, "engine", lambda: engine)
    with db.pooled_connection() as connection:
        connection.execute("CREATE TABLE t (n int)")
        connection.execute("INSERT INTO t VALUES (1)")
    with pytest.raises(RuntimeError), db.pooled_connection() as connection:
        connection.execute("INSERT INTO t VALUES (2)")
        raise RuntimeError
    with db.pooled_connection() as connection:  # a pool of one: the earlier connections went back
        assert connection.execute("SELECT n FROM t").fetchall() == [(1,)]
    assert engine.pool.checkedout() == 0


def test_the_snow_tables_use_the_pool_and_none_without_a_database(monkeypatch: pytest.MonkeyPatch) -> None:
    from app import db

    monkeypatch.setattr(db, "engine", lambda: None)
    assert db.postgres_days() is None
    monkeypatch.setattr(db, "engine", lambda: object())
    monkeypatch.setattr(db, "database_url", lambda: "postgresql+psycopg://x")
    assert db.postgres_days().connect is db.pooled_connection
