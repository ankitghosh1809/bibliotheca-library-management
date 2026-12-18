"""Start-up tasks and `flask --app app ...` commands."""

import click
from flask import current_app
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from werkzeug.security import generate_password_hash

from .auth import MIN_PASSWORD
from .config import ROOT
from .models import Book, User, audit, db
from .services.importer import import_legacy
from .services.notify import send_reminders
from .utils import ApiError, clean_code, clean_text


def create_tables() -> None:
    with db.engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            # several server instances may start together; take turns
            connection.execute(text("SELECT pg_advisory_xact_lock(724011)"))
        db.metadata.create_all(connection)


def add_admin(username: str, name: str, password: str, *, must_change: bool) -> User:
    code = clean_code(username, "Username")
    if len(password) < MIN_PASSWORD:
        raise ApiError(f"The password needs at least {MIN_PASSWORD} characters.")
    if db.session.scalar(select(User.id).where(User.code == code)):
        raise ApiError(f"{code} already exists.")
    user = User(code=code, name=clean_text(name, "Name"), role="admin",
                password_hash=generate_password_hash(password), must_change_password=must_change)
    db.session.add(user)
    db.session.flush()
    audit("new admin", code, None)
    db.session.commit()
    return user


def bootstrap() -> None:
    """Safe to run on every start: tables, the first admin, and optional sample books."""
    create_tables()
    config = current_app.config
    try:
        if config["ADMIN_USERNAME"] and config["ADMIN_PASSWORD"] and not db.session.scalar(
                select(User.id).where(User.role == "admin").limit(1)):
            add_admin(config["ADMIN_USERNAME"], "Administrator", config["ADMIN_PASSWORD"], must_change=True)
        if config["SEED_SAMPLE_BOOKS"] and not db.session.scalar(select(func.count(Book.id))):
            import_legacy(ROOT / "data" / "books.json")
            db.session.commit()
    except IntegrityError:  # another instance did it first
        db.session.rollback()
    except ApiError as error:
        db.session.rollback()
        current_app.logger.error("Start-up setup skipped: %s", error.message)


def register_commands(app) -> None:
    @app.cli.command("init-db")
    def init_db():
        """Create any missing tables."""
        create_tables()
        click.echo("Database ready.")

    @app.cli.command("create-admin")
    @click.argument("username")
    @click.option("--name", prompt="Full name")
    @click.password_option()
    def create_admin(username, name, password):
        """Create an administrator account."""
        try:
            user = add_admin(username, name, password, must_change=False)
        except ApiError as error:
            raise click.ClickException(error.message) from None
        click.echo(f"Administrator {user.code} created.")

    @app.cli.command("import-legacy")
    @click.argument("books", type=click.Path(exists=True), default="data/books.json")
    @click.argument("transactions", type=click.Path(exists=True), required=False)
    def import_old_data(books, transactions):
        """Import the JSON files used by the first version of this app."""
        try:
            result = import_legacy(books, transactions)
        except ApiError as error:
            raise click.ClickException(error.message) from None
        db.session.commit()
        click.echo(f"Imported {result}")

    @app.cli.command("send-reminders")
    def reminders():
        """Release uncollected reservations and email reminders."""
        click.echo(send_reminders())
