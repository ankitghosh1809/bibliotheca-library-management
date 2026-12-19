"""Alembic's environment: how migrations find the database and the models.

Used by `flask --app app db ...` in a terminal, and by library.schema.upgrade_database() when the app
starts (which passes in a connection that already holds the lock).

Writing a migration after you change library/models.py:
    flask --app app db migrate -m "what changed"
Then READ the file it wrote before applying it. Autogenerate cannot see a rename (it writes a drop
and an add, which would lose the data), and it cannot fill in values for rows that already exist.
Use op.batch_alter_table() for anything beyond adding a column: SQLite needs it, and on PostgreSQL it
is an ordinary ALTER TABLE. tests/test_migrations.py fails if models.py and the migrations disagree.
"""

from logging.config import fileConfig

from alembic import context

from library.models import db
from library.schema import migration_connection

config = context.config
if config.config_file_name is not None:  # only when started from `flask db ...`
    fileConfig(config.config_file_name, disable_existing_loggers=False)


def skip_empty_migrations(context_, revision, directives):
    """`flask db migrate` should not write a file when nothing changed."""
    if getattr(config.cmd_opts, "autogenerate", False) and directives[0].upgrade_ops.is_empty():
        directives[:] = []
        print("No changes in the tables were found.")


def run(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=db.metadata,
        compare_type=True,
        render_as_batch=True,
        process_revision_directives=skip_empty_migrations,
    )
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    raise SystemExit("--sql is not supported here. Run the command against a database instead.")

connection = config.attributes.get("connection")
if connection is not None:  # start-up upgrade
    run(connection)
else:  # from a terminal
    with migration_connection() as connection:
        run(connection)
