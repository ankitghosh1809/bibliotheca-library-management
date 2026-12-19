"""The tables are kept up to date by migrations. They must agree with models.py and be safe to run."""

import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, select, text

from conftest import give_back, make_app
from library.models import User, db
from library.schema import BASELINE, UPGRADE_LOCK, alembic_config, migration_connection, schema_ready, upgrade_database

ON_SQLITE = not os.environ.get("TEST_DATABASE_URL")
ROOT = Path(__file__).resolve().parent.parent


def head():
    return ScriptDirectory.from_config(alembic_config()).get_current_head()


def revision(app):
    with app.app_context(), db.engine.connect() as connection:
        return MigrationContext.configure(connection).get_current_revision()


def differences_from_models(connection):
    return compare_metadata(MigrationContext.configure(connection, opts={"compare_type": True}), db.metadata)


def index_sql(connection, name):
    if connection.dialect.name == "sqlite":
        return connection.execute(text("SELECT sql FROM sqlite_master WHERE type = 'index' AND name = :n"),
                                  {"n": name}).scalar()
    return connection.execute(text("SELECT indexdef FROM pg_indexes WHERE indexname = :n"), {"n": name}).scalar()


@contextmanager
def finished(app):
    try:
        yield app
    finally:
        with app.app_context():
            db.session.remove()
            db.engine.dispose()


def test_migrations_and_models_agree(app):
    """If this fails you changed models.py without writing a migration:
    flask --app app db migrate -m "what changed"   (then read the file it wrote)"""
    with app.app_context(), db.engine.connect() as connection:
        assert differences_from_models(connection) == []
    assert revision(app) == head()


def test_the_rules_that_stop_double_issue_survive_the_migrations(app):
    """Partial unique indexes: one open loan per copy, one active reservation per member and title."""
    with app.app_context(), db.engine.connect() as connection:
        for name in ("uq_open_loan_per_copy", "uq_active_hold"):
            assert "WHERE" in index_sql(connection, name).upper(), name


def test_every_migration_can_be_undone_and_redone(app):
    config = alembic_config()
    with app.app_context(), db.engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "base")
        assert not inspect(connection).has_table("users")
        command.upgrade(config, "head")
        assert differences_from_models(connection) == []
        for name in ("uq_open_loan_per_copy", "uq_active_hold"):
            assert "WHERE" in index_sql(connection, name).upper(), name


def test_going_back_a_step_and_forward_again_keeps_the_records(app, admin, add_book, add_member, issue):
    """A table that other tables point at (payments) is copied during the change. Nothing may be lost."""
    add_book("C1", price=100)
    member = add_member()
    loan = issue(member, "C1").get_json()["loan"]
    give_back(admin, "C1", "damaged")
    paid = admin.post(f"/api/members/{member['id']}/payments", {"method": "cash"}).get_json()["payment"]
    counts = {"loans": 1, "charges": 1, "payments": 1, "copies": 1}

    def stored(connection):
        return {table: connection.execute(text(f"SELECT count(*) FROM {table}")).scalar() for table in counts}

    config = alembic_config()
    with app.app_context():
        db.session.remove()
        with migration_connection() as connection:
            config.attributes["connection"] = connection
            command.downgrade(config, BASELINE)
            assert "returned_at" not in {c["name"] for c in inspect(connection).get_columns("loans")}
            assert not inspect(connection).has_table("closed_days")
            assert stored(connection) == counts
            for name in ("uq_open_loan_per_copy", "uq_active_hold"):
                assert "WHERE" in index_sql(connection, name).upper(), name
        db.engine.dispose()
        assert upgrade_database() is True  # the way a server does it when it starts
        with db.engine.connect() as connection:
            assert stored(connection) == counts
            assert differences_from_models(connection) == []
            assert connection.execute(text("SELECT returned_at FROM loans")).scalar() is None
            if connection.dialect.name == "sqlite":
                assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1  # switched back on
    assert admin.get(f"/api/members/{member['id']}").get_json()["payments"][0]["receipt_no"] == paid["receipt_no"]
    assert loan["id"]


def test_upgrading_again_changes_nothing(app):
    with app.app_context():
        assert upgrade_database() is False


def test_a_database_from_before_migrations_is_adopted(tmp_path):
    """The first release made its tables with create_all() and had no alembic_version table."""
    first = make_app(tmp_path, AUTO_MIGRATE="0")
    with finished(first):
        assert revision(first) is None
        with first.app_context(), db.engine.begin() as connection:
            config = alembic_config()
            config.attributes["connection"] = connection
            command.upgrade(config, BASELINE)  # the tables the first release made
            connection.execute(text("DROP TABLE alembic_version"))
            connection.execute(text(
                "INSERT INTO users (code, name, role, password_hash, active, must_change_password, "
                "failed_logins, session_version, lock_version, created_at) "
                "VALUES ('OLD1', 'Old member', 'member', 'x', true, false, 0, 0, 0, '2026-01-01 00:00:00')"))

    with finished(make_app(tmp_path, keep_data=True)) as app:  # the normal start
        assert revision(app) == head()
        with app.app_context():
            assert db.session.scalar(select(User.name).where(User.code == "OLD1")) == "Old member"
            with db.engine.connect() as connection:
                assert differences_from_models(connection) == []


def test_auto_migrate_can_be_switched_off(tmp_path):
    with finished(make_app(tmp_path, AUTO_MIGRATE="0")) as app:
        with app.app_context():
            assert not schema_ready()
        result = app.test_cli_runner().invoke(args=["init-db"])
        assert result.exit_code == 0 and "Database updated" in result.output
        with app.app_context():
            assert schema_ready()
        assert revision(app) == head()


def test_flask_db_commands_are_available(app):
    result = app.test_cli_runner().invoke(args=["db", "current"])
    assert result.exit_code == 0, result.output
    result = app.test_cli_runner().invoke(args=["db", "upgrade"])
    assert result.exit_code == 0, result.output


# What a hosted server does when it starts: build the app.
START_SERVER = "from library import create_app; create_app()"


def waiting_for_the_lock(connection):
    return connection.execute(text(
        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted "
        "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())")).scalar()


def wait_until_queued(connection, servers, how_many):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        for server in servers:
            if server.poll() is not None:  # it ended instead of waiting for its turn
                pytest.fail("a server did not wait for its turn:\n" + server.stderr.read())
        if waiting_for_the_lock(connection) == how_many:
            return
        time.sleep(0.2)
    pytest.fail("the servers never queued up behind the lock")


@pytest.mark.skipif(ON_SQLITE, reason="servers only queue up on a shared database")
def test_servers_starting_together_take_turns(tmp_path):
    """The test plays a server that is in the middle of upgrading: it holds the start-up lock.
    Three more servers start meanwhile. They must wait, then each finish cleanly once it is released."""
    with finished(make_app(tmp_path, AUTO_MIGRATE="0")) as empty, empty.app_context():  # no tables yet
        env = {**os.environ, "DATABASE_URL": os.environ["TEST_DATABASE_URL"], "SECRET_KEY": "test-secret",
               "ADMIN_USERNAME": "admin", "ADMIN_PASSWORD": "first-password", "VERCEL": "", "AUTO_MIGRATE": "1"}
        servers = []
        try:
            with db.engine.connect() as busy:
                busy.execute(text(f"SELECT pg_advisory_lock({UPGRADE_LOCK})"))
                try:
                    servers = [subprocess.Popen([sys.executable, "-c", START_SERVER], env=env, cwd=ROOT,
                                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                               for _ in range(3)]
                    wait_until_queued(busy, servers, 3)
                    assert not inspect(busy).has_table("users")  # nobody jumped the queue
                finally:
                    busy.rollback()
                    busy.execute(text(f"SELECT pg_advisory_unlock({UPGRADE_LOCK})"))
                    busy.commit()
            for server in servers:
                _, errors = server.communicate(timeout=90)
                assert server.returncode == 0 and "Traceback" not in errors, errors
        finally:
            for server in servers:
                if server.poll() is None:
                    server.kill()
                    server.communicate()
        assert revision(empty) == head()
        assert len(db.session.scalars(select(User.id).where(User.role == "admin")).all()) == 1
