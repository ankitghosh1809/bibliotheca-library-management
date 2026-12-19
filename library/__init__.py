"""Bibliotheca: a small library management system."""

import mimetypes

from flask import Flask, jsonify, render_template, request
from flask_migrate import Migrate
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from werkzeug.exceptions import HTTPException

from . import auth
from .cli import bootstrap, register_commands
from .config import INSTANCE, ROOT, load_config
from .models import db
from .routes import catalogue, closures, loans, members, reports
from .utils import ApiError

# Some Windows machines report .js as plain text, and browsers then refuse to run it.
mimetypes.add_type("text/javascript", ".js")

# Only our own scripts and styles may run or load; injected markup stays inert.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' https://fonts.googleapis.com; "
    "font-src https://fonts.gstatic.com; img-src 'self' data:; connect-src 'self'; "
    "base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
)


def create_app(overrides: dict | None = None) -> Flask:
    app = Flask(__name__, root_path=str(ROOT), instance_path=str(INSTANCE),
                static_folder="public/static", static_url_path="/static", template_folder="templates")
    app.config.update(load_config(overrides))

    missing = app.config["MISSING_SETTINGS"]
    if missing:
        message = f"Not set up yet. Add these environment variables and redeploy: {', '.join(missing)}."

        @app.before_request
        def not_configured():
            return jsonify(error=message), 503

        return app

    db.init_app(app)
    Migrate(app, db, directory=str(ROOT / "migrations"))  # adds the `flask db` commands
    for blueprint in (auth.bp, catalogue.bp, closures.bp, loans.bp, members.bp, reports.bp):
        app.register_blueprint(blueprint)
    register_commands(app)
    _register_error_handlers(app)

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.after_request
    def security_headers(response):
        response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("X-Frame-Options", "DENY")
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    with app.app_context():
        try:
            bootstrap()
        except SQLAlchemyError:
            # Keep serving: the page can still say what is wrong, and `flask db upgrade` can still run.
            app.logger.exception("Database not reachable, or its tables could not be updated, at start-up")
    return app


def _register_error_handlers(app: Flask) -> None:
    def reply(message, status):
        db.session.rollback()
        return jsonify(error=message), status

    @app.errorhandler(ApiError)
    def known(error):
        return reply(error.message, error.status)

    @app.errorhandler(IntegrityError)
    def clash(_error):
        return reply("That clashes with an existing record. Refresh and try again.", 409)

    @app.errorhandler(OperationalError)
    def database_trouble(_error):
        app.logger.exception("Database error")
        return reply("The database is busy or unreachable. Please try again.", 503)

    @app.errorhandler(HTTPException)
    def http(error):
        if request.path.startswith("/api/"):
            return reply(error.description, error.code)
        return error

    @app.errorhandler(Exception)
    def unexpected(_error):
        app.logger.exception("Unhandled error")
        return reply("Something went wrong on our side. Please try again.", 500)
