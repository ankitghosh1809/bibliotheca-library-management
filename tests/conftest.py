"""Test fixtures. Runs on SQLite; set TEST_DATABASE_URL to run on PostgreSQL."""

import itertools
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine, text

from library import create_app, utils
from library.config import normalise_database_url
from library.models import Loan, db

ADMIN_FIRST_PASSWORD = "first-password"
PASSWORD = "a-good-password"


class Client:
    """A browser: keeps cookies and sends the CSRF token like the real page does."""

    def __init__(self, app):
        self.http = app.test_client()
        self.token = self.http.get("/api/auth/session").get_json()["csrf"]

    def request(self, method, url, json=None, headers=None):
        response = self.http.open(url, method=method, json=json,
                                  headers={"X-CSRF-Token": self.token, **(headers or {})})
        if response.is_json and isinstance(response.get_json(), dict):
            self.token = response.get_json().get("csrf", self.token)
        return response

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def post(self, url, json=None, **kw):
        return self.request("POST", url, json={} if json is None else json, **kw)

    def patch(self, url, json, **kw):
        return self.request("PATCH", url, json=json, **kw)

    def delete(self, url, **kw):
        return self.request("DELETE", url, **kw)

    def login(self, code, password):
        return self.post("/api/auth/login", {"username": code, "password": password})

    def first_login(self, code, temporary):
        assert self.login(code, temporary).status_code == 200
        changed = self.post("/api/auth/password", {"current_password": temporary, "new_password": PASSWORD})
        assert changed.status_code == 200, changed.get_json()
        return self


def copy_status(admin, barcode):
    books = admin.get(f"/api/books?q={barcode}").get_json()["books"]
    return next(c["status"] for b in books for c in b["copies"] if c["barcode"] == barcode)


def give_back(admin, barcode, condition="good"):
    loan = admin.get(f"/api/loans/lookup?barcode={barcode}").get_json()["loan"]
    return admin.post(f"/api/loans/{loan['id']}/return", {"condition": condition})


def make_app(tmp_path, *, keep_data=False, **extra):
    url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'test.db'}"
    if not url.startswith("sqlite") and not keep_data:  # start every test from an empty database
        engine = create_engine(normalise_database_url(url))
        with engine.begin() as connection:
            connection.execute(text("DROP SCHEMA public CASCADE"))
            connection.execute(text("CREATE SCHEMA public"))
        engine.dispose()
    settings = {
        "DATABASE_URL": url, "SECRET_KEY": "test-secret", "TESTING": "1", "VERCEL": "",
        "ADMIN_USERNAME": "admin", "ADMIN_PASSWORD": ADMIN_FIRST_PASSWORD,
        "SEED_SAMPLE_BOOKS": "", "SMTP_HOST": "", "CRON_SECRET": "",
        "LOAN_DAYS": "14", "FINE_PER_DAY": "5", "DAMAGE_FEE": "150", "LOST_MULTIPLIER": "2",
        "MAX_LOANS": "3", "MAX_RENEWALS": "2", "HOLD_DAYS": "3", "TIMEZONE": "Asia/Kolkata",
    }
    return create_app({**settings, **extra})


@pytest.fixture
def app(tmp_path):
    application = make_app(tmp_path)
    yield application
    with application.app_context():
        db.session.remove()
        db.engine.dispose()


@pytest.fixture
def admin(app):
    return Client(app).first_login("admin", ADMIN_FIRST_PASSWORD)


@pytest.fixture
def anonymous(app):
    return Client(app)


@pytest.fixture
def add_book(admin):
    numbers = itertools.count(1)

    def _add(*barcodes, price=850, title=None, **extra):
        n = next(numbers)
        response = admin.post("/api/books", {
            "title": title or f"Book {n}", "author": "An Author", "genre": "Testing", "price": price,
            "barcodes": list(barcodes) or [f"BK{n:03d}"], **extra})
        assert response.status_code == 201, response.get_json()
        return response.get_json()["book"]
    return _add


@pytest.fixture
def add_member(admin):
    numbers = itertools.count(1)

    def _add(code=None, name="Test Member", email=None):
        code = code or f"STU{next(numbers):03d}"
        response = admin.post("/api/members", {"member_id": code, "name": name, "email": email})
        assert response.status_code == 201, response.get_json()
        data = response.get_json()
        return {"id": data["member"]["id"], "code": data["member"]["member_id"],
                "password": data["temporary_password"]}
    return _add


@pytest.fixture
def member_client(app, add_member):
    def _make(**kwargs):
        member = add_member(**kwargs)
        return Client(app).first_login(member["code"], member["password"]), member
    return _make


@pytest.fixture
def issue(admin):
    def _issue(member, barcode):
        return admin.post("/api/issue", {"member_id": member["code"], "barcode": barcode})
    return _issue


@pytest.fixture
def age_loan(app):
    """Move a loan into the past, as if it was issued `days` earlier than it was."""
    def _age(loan_id, days):
        with app.app_context():
            loan = db.session.get(Loan, loan_id)
            loan.issued_on -= timedelta(days=days)
            loan.due_on -= timedelta(days=days)
            db.session.commit()
    return _age


class Clock:
    """Freezes the time the app sees. It starts on Monday 7 December 2026, 10:00 in India.

    Times are the library's local time (India). Move on with advance(hours=25) or jump with set()."""

    def __init__(self, monkeypatch):
        clock = self
        self.utc = datetime(2026, 12, 7, 4, 30)

        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                moment = clock.utc.replace(tzinfo=timezone.utc)
                return moment.astimezone(tz) if tz else clock.utc

        monkeypatch.setattr(utils, "datetime", Frozen)

    def set(self, year, month, day, hour=10, minute=0):
        local = datetime(year, month, day, hour, minute, tzinfo=ZoneInfo("Asia/Kolkata"))
        self.utc = local.astimezone(timezone.utc).replace(tzinfo=None)

    def advance(self, **kwargs):
        self.utc += timedelta(**kwargs)


@pytest.fixture
def clock(monkeypatch):
    return Clock(monkeypatch)


@pytest.fixture
def librarian(app, admin):
    """A librarian (not an administrator), signed in."""
    staff = admin.post("/api/staff", {"username": "desk", "name": "Desk", "role": "librarian"}).get_json()
    return Client(app).first_login("desk", staff["temporary_password"])
