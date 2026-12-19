"""Keeping the database's tables in step with the code, using the migrations in migrations/.

The app does this by itself when it starts (unless AUTO_MIGRATE=0). To work by hand:
    flask --app app db migrate -m "what changed"   write a new migration after editing models.py
    flask --app app db upgrade                     apply migrations
"""

from contextlib import contextmanager

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from flask import current_app
from sqlalchemy import inspect, text

from .config import ROOT
from .models import db

# The tables exactly as the first release made them with create_all(), before migrations existed.
BASELINE = "0001"

# Servers that start at the same moment queue up on this PostgreSQL lock. Any number will do, as
# long as every server uses the same one.
UPGRADE_LOCK = 724011


def alembic_config() -> Config:
    config = Config()
    config.set_main_option("script_location", str(ROOT / "migrations"))
    return config


def _revision(connection) -> str | None:
    return MigrationContext.configure(connection).get_current_revision()


@contextmanager
def migration_connection():
    """A connection whose whole upgrade is one transaction (on PostgreSQL: all of it, or none of it).

    On SQLite, changing a table means copying it into a new one, which foreign keys would forbid
    while other tables still point at it. So they are switched off meanwhile, and checked afterwards.
    """
    with db.engine.connect() as connection:
        sqlite = connection.dialect.name == "sqlite"
        if sqlite:
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
            connection.commit()  # the pragma only works outside a transaction
        try:
            with connection.begin():
                yield connection
                if sqlite and connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall():
                    raise RuntimeError("The upgrade left rows that point at records which don't exist. Nothing was kept.")
        finally:
            if sqlite:
                connection.exec_driver_sql("PRAGMA foreign_keys=ON")
                connection.commit()


def schema_ready() -> bool:
    """Do the tables exist at all?"""
    return inspect(db.engine).has_table("users")


def upgrade_database() -> bool:
    """Bring the tables up to date. Safe on every start, and with several servers starting at once.

    Returns True if it changed anything.
    """
    config = alembic_config()
    head = ScriptDirectory.from_config(config).get_current_head()
    with db.engine.connect() as connection:
        if _revision(connection) == head:
            return False  # the usual case: one quick query and done

    with migration_connection() as connection:
        if connection.dialect.name == "postgresql":
            # Servers starting together take turns. The lock ends with this transaction, so it
            # also works behind the connection poolers that hosted databases use.
            connection.execute(text(f"SELECT pg_advisory_xact_lock({UPGRADE_LOCK})"))
        current = _revision(connection)
        if current == head:
            return False  # another server finished while we waited
        config.attributes["connection"] = connection
        if current is None and inspect(connection).has_table("users"):
            # Made by the first release, before migrations existed: it already matches the baseline.
            current_app.logger.info("Adopting an existing database into migrations.")
            command.stamp(config, BASELINE)
        command.upgrade(config, "head")
    return True
