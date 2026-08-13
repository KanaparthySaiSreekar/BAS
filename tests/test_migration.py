"""The migration must produce exactly the schema the models expect.

Running it is not enough - a migration that drifts from the models fails in
production long after it was written, so this compares the tables, columns,
unique constraints and indexes it actually creates against `Base.metadata`.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect

from models import Base

ROOT = Path(__file__).resolve().parents[1]


def _alembic_config(url: str):
    from alembic.config import Config

    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))
    config.set_main_option("sqlalchemy.url", url)
    return config


@pytest.fixture
def migrated_engine(tmp_path, monkeypatch):
    """A SQLite database built by running `alembic upgrade head`."""
    from alembic import command

    db_path = tmp_path / "migrated.db"
    url = f"sqlite:///{db_path}"
    # env.py reads the URL from settings, so point settings at the temp DB.
    monkeypatch.setattr("core.config.settings.database_url", url)

    command.upgrade(_alembic_config(url), "head")
    engine = create_engine(url)
    yield engine
    engine.dispose()


@pytest.fixture
def model_engine(tmp_path):
    """The same schema, built straight from the models."""
    engine = create_engine(f"sqlite:///{tmp_path / 'models.db'}")
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


def test_migration_creates_every_table(migrated_engine):
    tables = set(inspect(migrated_engine).get_table_names()) - {"alembic_version"}

    assert tables == set(Base.metadata.tables)


def test_migrated_columns_match_the_models(migrated_engine, model_engine):
    migrated = inspect(migrated_engine)
    modelled = inspect(model_engine)

    for table in sorted(Base.metadata.tables):
        from_migration = {
            (c["name"], type(c["type"]).__name__, bool(c["nullable"]))
            for c in migrated.get_columns(table)
        }
        from_models = {
            (c["name"], type(c["type"]).__name__, bool(c["nullable"]))
            for c in modelled.get_columns(table)
        }
        assert from_migration == from_models, f"column drift in {table}"


def test_unique_constraints_match(migrated_engine, model_engine):
    migrated = inspect(migrated_engine)
    modelled = inspect(model_engine)

    for table in sorted(Base.metadata.tables):
        from_migration = {
            tuple(sorted(c["column_names"])) for c in migrated.get_unique_constraints(table)
        }
        from_models = {
            tuple(sorted(c["column_names"])) for c in modelled.get_unique_constraints(table)
        }
        assert from_migration == from_models, f"unique-constraint drift in {table}"


def test_indexes_match(migrated_engine, model_engine):
    migrated = inspect(migrated_engine)
    modelled = inspect(model_engine)

    for table in sorted(Base.metadata.tables):
        from_migration = {
            (idx["name"], tuple(idx["column_names"]), bool(idx["unique"]))
            for idx in migrated.get_indexes(table)
        }
        from_models = {
            (idx["name"], tuple(idx["column_names"]), bool(idx["unique"]))
            for idx in modelled.get_indexes(table)
        }
        assert from_migration == from_models, f"index drift in {table}"


def test_dedup_constraint_survives_the_migration(migrated_engine):
    """The dedup guard is load-bearing; assert it explicitly."""
    constraints = inspect(migrated_engine).get_unique_constraints("notifications")

    assert any(
        set(c["column_names"]) == {"alert_id", "show_id", "event_type"} for c in constraints
    )


def test_downgrade_removes_everything(tmp_path, monkeypatch):
    from alembic import command

    url = f"sqlite:///{tmp_path / 'roundtrip.db'}"
    monkeypatch.setattr("core.config.settings.database_url", url)
    config = _alembic_config(url)

    command.upgrade(config, "head")
    command.downgrade(config, "base")

    engine = create_engine(url)
    remaining = set(inspect(engine).get_table_names()) - {"alembic_version"}
    engine.dispose()

    assert remaining == set()
