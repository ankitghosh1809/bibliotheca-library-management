"""Shared helpers: API errors, input validation, money and dates."""

import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from flask import current_app, request

_CODE_RE = re.compile(r"[A-Z0-9][A-Z0-9._-]{0,31}")
_EMAIL_RE = re.compile(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+")


class ApiError(Exception):
    """An error whose message is safe to show to the user."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def today() -> date:
    """The library's local date, not the server's (hosts usually run on UTC)."""
    return datetime.now(ZoneInfo(current_app.config["TIMEZONE"])).date()


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ── Input validation ──────────────────────────────────────────

def json_body() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ApiError("Send a JSON object.")
    return data


def clean_text(value, label, *, max_len=120, required=True):
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise ApiError(f"{label} is required.")
        return None
    if not isinstance(value, str):
        raise ApiError(f"{label} must be text.")
    value = value.strip()
    if len(value) > max_len:
        raise ApiError(f"{label} can be at most {max_len} characters.")
    # control characters and lone surrogates break databases, emails and exports
    if any(ord(ch) < 32 or 0xD800 <= ord(ch) <= 0xDFFF for ch in value):
        raise ApiError(f"{label} contains characters that are not allowed.")
    return value


def clean_code(value, label):
    """Member IDs and barcodes: letters, digits, '.', '-' and '_' (stored upper-case)."""
    value = clean_text(value, label, max_len=32).upper()
    if not _CODE_RE.fullmatch(value):
        raise ApiError(f"{label} may only use letters, digits, '.', '-' and '_'.")
    return value


def clean_email(value, label="Email"):
    value = clean_text(value, label, max_len=254, required=False)
    if value and not _EMAIL_RE.fullmatch(value):
        raise ApiError(f"{label} doesn't look like an email address.")
    return value


def clean_date(value, label) -> date:
    """A day written as 2026-12-25."""
    text = value.strip() if isinstance(value, str) else ""
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        raise ApiError(f"{label} must be a date like 2026-12-25.")
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ApiError(f"{label} is not a real date.") from None


def clean_id(value, label):
    """A database id sent in a JSON body."""
    if type(value) is int and 0 < value < 2**31:
        return value
    raise ApiError(f"{label} is missing or invalid.")


def clean_isbn(value):
    """Return a valid ISBN-10/13 without separators, or None if blank."""
    value = clean_text(value, "ISBN", max_len=20, required=False)
    if value is None:
        return None
    isbn = value.replace("-", "").replace(" ", "").upper()
    if re.fullmatch(r"[0-9]{13}", isbn):
        valid = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(isbn)) % 10 == 0
    elif re.fullmatch(r"[0-9]{9}[0-9X]", isbn):
        valid = sum((10 - i) * (10 if d == "X" else int(d)) for i, d in enumerate(isbn)) % 11 == 0
    else:
        valid = False
    if not valid:
        raise ApiError("That ISBN is not valid. Check the digits.")
    return isbn


# ── Money (stored as whole paise, never floats) ───────────────

def to_paise(value, label="Amount") -> int:
    if value is None or isinstance(value, bool) or (isinstance(value, str) and not value.strip()):
        raise ApiError(f"{label} is required.")
    try:
        amount = Decimal(str(value).strip())
    except InvalidOperation:
        raise ApiError(f"{label} must be a number.") from None
    if not amount.is_finite() or amount < 0 or amount > 1_000_000:
        raise ApiError(f"{label} must be between 0 and 10,00,000.")
    if amount != amount.quantize(Decimal("0.01")):
        raise ApiError(f"{label} can have at most two decimal places.")
    return int(amount * 100)


def rupees(paise: int):
    return paise / 100 if paise % 100 else paise // 100


def receipt_no(payment_id):
    return f"RCPT-{payment_id:06d}" if payment_id else None


def csv_safe(value) -> str:
    """Stop spreadsheet programs from running an exported cell as a formula."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text
