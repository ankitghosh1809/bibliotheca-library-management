"""Settings, read from environment variables. See .env.example for the full list."""

import os
import re
import secrets
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent.parent
INSTANCE = ROOT / "instance"

# Parameters the PostgreSQL driver understands. Hosting providers sometimes append
# others to the connection string, which would make the connection fail.
_PG_PARAMS = {"sslmode", "sslrootcert", "sslcert", "sslkey", "sslnegotiation", "channel_binding",
              "connect_timeout", "application_name", "options", "target_session_attrs", "gssencmode"}

_DEFAULTS = {
    "TIMEZONE": "Asia/Kolkata",
    "LOAN_DAYS": "14",
    "FINE_PER_DAY": "5",        # rupees
    "DAMAGE_FEE": "150",        # rupees
    "LOST_MULTIPLIER": "2",     # times the book's price
    "MAX_LOANS": "3",
    "MAX_RENEWALS": "2",
    "HOLD_DAYS": "3",
    "UNDO_HOURS": "24",         # how long a librarian may undo a return (admins: always)
    "CLOSED_WEEKDAYS": "",      # the weekly day(s) off, e.g. "sun" or "sat,sun"
    "AUTO_MIGRATE": "1",        # update the tables when the app starts
    "CRON_SECRET": "",
    "SMTP_HOST": "",
    "SMTP_PORT": "587",
    "SMTP_USER": "",
    "SMTP_PASSWORD": "",
    "SMTP_FROM": "",
    "ADMIN_USERNAME": "",
    "ADMIN_PASSWORD": "",
    "SEED_SAMPLE_BOOKS": "",
}
_NUMBERS = ("LOAN_DAYS", "MAX_LOANS", "MAX_RENEWALS", "HOLD_DAYS", "UNDO_HOURS", "SMTP_PORT")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def parse_weekdays(text: str) -> frozenset[int]:
    """'sun' or 'Saturday, Sunday' -> {6} or {5, 6} (Monday is 0)."""
    days = set()
    for word in re.split(r"[,\s]+", text.strip().lower()):
        if not word:
            continue
        found = [i for i, name in enumerate(WEEKDAYS) if word in (name.lower(), name[:3].lower())]
        if not found:
            raise ValueError(f"CLOSED_WEEKDAYS: '{word}' is not a day of the week. Use names like sun or saturday.")
        days.add(found[0])
    if len(days) == len(WEEKDAYS):
        raise ValueError("CLOSED_WEEKDAYS can't close every day of the week.")
    return frozenset(days)


def normalise_database_url(url: str) -> str:
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            url = "postgresql+psycopg://" + url[len(prefix):]
    if url.startswith("postgresql+psycopg://"):
        parts = urlsplit(url)
        query = urlencode([(k, v) for k, v in parse_qsl(parts.query) if k in _PG_PARAMS])
        url = urlunsplit(parts._replace(query=query))
    return url


def _local_secret() -> str:
    """A random key kept in instance/ so local logins survive a restart."""
    INSTANCE.mkdir(exist_ok=True)
    path = INSTANCE / "secret_key"
    if not path.exists():
        path.write_text(secrets.token_hex(32))
        path.chmod(0o600)
    return path.read_text().strip()


def load_config(overrides: dict | None = None) -> dict:
    env = {**os.environ, **(overrides or {})}
    hosted = bool(env.get("VERCEL") or env.get("AWS_LAMBDA_FUNCTION_NAME"))
    config = {name: env.get(name) or default for name, default in _DEFAULTS.items()}
    for name in _NUMBERS:
        config[name] = int(config[name])
    for name in ("FINE_PER_DAY", "DAMAGE_FEE", "LOST_MULTIPLIER"):
        float(config[name])  # a typo should stop start-up, not a return at the desk
    config["CLOSED_WEEKDAY_SET"] = parse_weekdays(config["CLOSED_WEEKDAYS"])
    config["AUTO_MIGRATE"] = str(config["AUTO_MIGRATE"]).strip().lower() not in ("0", "false", "no", "off")

    database_url = env.get("DATABASE_URL") or env.get("POSTGRES_URL")
    secret = env.get("SECRET_KEY")
    missing = []
    if hosted:
        # A hosted deployment has no permanent disk, so never fall back to a local file.
        missing = [n for n, v in (("DATABASE_URL", database_url), ("SECRET_KEY", secret)) if not v]
    else:
        if not database_url:
            INSTANCE.mkdir(exist_ok=True)
            database_url = f"sqlite:///{INSTANCE / 'library.db'}"
        secret = secret or _local_secret()

    database_url = normalise_database_url(database_url) if database_url else "sqlite://"
    if database_url.startswith("sqlite"):
        engine = {"connect_args": {"timeout": 15}}
    else:
        engine = {
            "pool_pre_ping": True,
            "pool_recycle": 300,
            # prepared statements break behind the connection poolers Neon and Supabase use
            "connect_args": {"prepare_threshold": None, "connect_timeout": 10},
        }

    config.update(
        MISSING_SETTINGS=missing,
        SECRET_KEY=secret,
        SQLALCHEMY_DATABASE_URI=database_url,
        SQLALCHEMY_ENGINE_OPTIONS=engine,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=hosted or env.get("SESSION_COOKIE_SECURE") == "1",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        MAX_CONTENT_LENGTH=1_000_000,
        TESTING=bool(env.get("TESTING")),
    )
    return config
