"""Alembic revisions: a fresh database and an upgraded one both end up with the schema the models describe."""

import os
import subprocess
import sys
from pathlib import Path

import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext

from app import models  # noqa: F401  (register tables)
from app.core.db import Base

API = Path(__file__).resolve().parents[1]


def alembic(db: Path, *args: str) -> None:
    env = {
        **os.environ,
        "DATABASE_URL": f"sqlite+aiosqlite:///{db.as_posix()}",
        "PYTHONPATH": os.pathsep.join(p for p in sys.path if p),
    }
    done = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(API / "alembic.ini"), *args],
        cwd=db.parent,  # not the api folder, so no local .env is picked up
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert done.returncode == 0, done.stderr[-2000:]


def tables(db: Path) -> set[str]:
    engine = sa.create_engine(f"sqlite:///{db.as_posix()}")
    try:
        return set(sa.inspect(engine).get_table_names())
    finally:
        engine.dispose()


def drift(db: Path) -> list:
    """What alembic would still have to change for the database to match the models."""
    engine = sa.create_engine(f"sqlite:///{db.as_posix()}")
    try:
        with engine.connect() as conn:
            diffs = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    finally:
        engine.dispose()
    return [d for d in diffs if "alembic_version" not in str(d)]


def test_a_fresh_database_matches_the_models(tmp_path):
    db = tmp_path / "fresh.db"
    alembic(db, "upgrade", "head")
    assert {"chat_threads", "chat_messages"} <= tables(db)
    assert drift(db) == []


def test_upgrading_a_database_from_before_chat_history_matches_the_models(tmp_path):
    db = tmp_path / "upgraded.db"
    alembic(db, "upgrade", "head")
    alembic(db, "downgrade", "0001_baseline")  # the schema production had before chat history
    assert not {"chat_threads", "chat_messages"} & tables(db)
    assert drift(db)  # the drift check can see a missing table

    alembic(db, "upgrade", "head")
    assert {"chat_threads", "chat_messages"} <= tables(db)
    assert drift(db) == []
    alembic(db, "upgrade", "head")  # running it again changes nothing
    assert drift(db) == []
