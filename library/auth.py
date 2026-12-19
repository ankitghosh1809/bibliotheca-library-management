"""Sign-in, sessions, CSRF protection and role checks."""

import hmac
import secrets
from datetime import timedelta
from functools import wraps

from flask import Blueprint, current_app, g, jsonify, request, session
from sqlalchemy import select, update
from werkzeug.security import check_password_hash, generate_password_hash

from .config import WEEKDAYS
from .models import User, audit, db
from .utils import ApiError, clean_text, json_body, utcnow

bp = Blueprint("auth", __name__, url_prefix="/api/auth")

MAX_FAILED_LOGINS = 5
LOCKOUT = timedelta(minutes=15)
MIN_PASSWORD = 8
_LOGIN_FAILED = "Wrong ID or password. After 5 wrong tries an account is locked for 15 minutes."
_DUMMY_HASH = generate_password_hash(secrets.token_hex(16))


def temporary_password() -> str:
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"  # no look-alikes
    return "".join(secrets.choice(alphabet) for _ in range(10))


# ── Who is asking? ────────────────────────────────────────────

def current_user() -> User | None:
    if "user" not in g:
        g.user = None
        user_id = session.get("uid")
        if user_id is not None:
            user = db.session.get(User, user_id)
            if user and user.active and user.session_version == session.get("sv"):
                g.user = user
            else:
                session.clear()
    return g.user


def require(*roles):
    """Allow only signed-in users (with one of `roles`, if any are given)."""
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            user = current_user()
            if user is None:
                raise ApiError("Please sign in.", 401)
            if user.must_change_password:
                raise ApiError("Change your temporary password first.", 403)
            if roles and user.role not in roles:
                raise ApiError("You don't have permission to do that.", 403)
            return view(*args, **kwargs)
        return wrapped
    return decorator


signed_in = require()
staff_only = require("admin", "librarian")
admin_only = require("admin")


# ── CSRF ──────────────────────────────────────────────────────

def _csrf_token() -> str:
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


@bp.before_app_request
def check_csrf():
    """Every change must carry the token this site handed to this browser."""
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        expected = session.get("csrf", "")
        sent = request.headers.get("X-CSRF-Token", "")
        if not expected or not hmac.compare_digest(sent.encode(), expected.encode()):
            raise ApiError("Your session has expired. Reload the page and try again.", 403)


# ── Routes ────────────────────────────────────────────────────

def _session_payload() -> dict:
    config = current_app.config
    user = current_user()
    return {
        "user": None if user is None else {
            "id": user.id, "code": user.code, "name": user.name, "role": user.role,
            "must_change_password": user.must_change_password,
        },
        "csrf": _csrf_token(),
        "policy": {
            "loan_days": config["LOAN_DAYS"],
            "fine_per_day": float(config["FINE_PER_DAY"]),
            "damage_fee": float(config["DAMAGE_FEE"]),
            "lost_multiplier": float(config["LOST_MULTIPLIER"]),
            "max_loans": config["MAX_LOANS"],
            "undo_hours": config["UNDO_HOURS"],
            "closed_weekdays": [WEEKDAYS[day] for day in sorted(config["CLOSED_WEEKDAY_SET"])],
        },
    }


@bp.get("/session")
def get_session():
    return jsonify(_session_payload())


def _count_attempt(user: User) -> bool:
    """Count this try before checking it, so parallel guesses can't slip past the limit."""
    now = utcnow()
    if user.locked_until:
        if user.locked_until > now:
            return False
        user.failed_logins, user.locked_until = 0, None
        db.session.flush()
    db.session.execute(update(User).where(User.id == user.id).values(failed_logins=User.failed_logins + 1))
    db.session.refresh(user)
    allowed = user.failed_logins <= MAX_FAILED_LOGINS
    if user.failed_logins >= MAX_FAILED_LOGINS:
        user.locked_until = now + LOCKOUT
    db.session.commit()
    return allowed


@bp.post("/login")
def login():
    data = json_body()
    code = clean_text(data.get("username"), "ID", max_len=32).upper()
    password = data.get("password")
    if not isinstance(password, str) or not 0 < len(password) <= 200:
        raise ApiError(_LOGIN_FAILED, 401)

    user = db.session.scalar(select(User).where(User.code == code))
    allowed = _count_attempt(user) if user else False
    # always do the hashing work, so response time doesn't reveal which IDs exist
    correct = check_password_hash(user.password_hash if user else _DUMMY_HASH, password)
    if not (user and allowed and correct and user.active):
        raise ApiError(_LOGIN_FAILED, 401)

    user.failed_logins, user.locked_until = 0, None
    db.session.commit()
    session.clear()
    session.permanent = True
    session["uid"], session["sv"] = user.id, user.session_version
    g.user = user
    return jsonify(_session_payload())


@bp.post("/logout")
def logout():
    session.clear()
    g.user = None
    return jsonify(_session_payload())


@bp.post("/password")
def change_password():
    user = current_user()
    if user is None:
        raise ApiError("Please sign in.", 401)
    data = json_body()
    current, new = data.get("current_password"), data.get("new_password")
    if not isinstance(current, str) or len(current) > 200 or not check_password_hash(user.password_hash, current):
        raise ApiError("Your current password is wrong.")
    if not isinstance(new, str) or not MIN_PASSWORD <= len(new) <= 200:
        raise ApiError(f"The new password needs at least {MIN_PASSWORD} characters.")
    if new == current or new.upper() == user.code:
        raise ApiError("Pick a password that is different from the old one and from your ID.")
    user.password_hash = generate_password_hash(new)
    user.must_change_password = False
    user.session_version += 1  # signs out every other browser
    session["sv"] = user.session_version
    audit("password change", user.code, user)
    db.session.commit()
    return jsonify(_session_payload())
