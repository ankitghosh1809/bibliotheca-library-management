"""Imports, exports, ISBN lookup, reminders and the daily job."""

import io
import json
from pathlib import Path

import pytest
from conftest import Client, make_app

from library import create_app
from library.models import db
from library.services import isbn as open_library
from library.services import notify
from library.services.importer import import_legacy

ROOT = Path(__file__).resolve().parent.parent


def test_edit_a_book(admin, add_book):
    book = add_book("C1")
    response = admin.patch(f"/api/books/{book['id']}", {"title": "New title", "price": "99.50"})
    assert response.get_json()["book"]["title"] == "New title"
    assert response.get_json()["book"]["price"] == 99.5


def test_member_csv_import(app, admin):
    data = "\ufeffMember_ID,Name,Email\nS1,Asha,asha@example.com\nS2,Ravi,\nS1,Again,\nbad id,x,\nS3,Meera,not-an-email\n"
    result = admin.post("/api/members/import", {"csv": data}).get_json()
    assert [c["member_id"] for c in result["created"]] == ["S1", "S2"]
    assert [s["line"] for s in result["skipped"]] == [4, 5, 6]
    password = result["created"][0]["temporary_password"]
    assert Client(app).login("s1", password).status_code == 200


def test_book_csv_import_groups_copies_and_export_round_trips(admin):
    data = ("barcode,title,author,genre,price,isbn\n"
            "A1,Clean Code,Robert C. Martin,Programming,850,9780132350884\n"
            "A2,Clean Code,Robert C. Martin,Programming,850,9780132350884\n"
            "A3,=HYPERLINK(1),Someone,Odd,10,\n"
            "A1,Duplicate,Someone,Odd,10,\n"
            "A4,No price,Someone,Odd,,\n")
    result = admin.post("/api/books/import", {"csv": data}).get_json()
    assert result["added"] == 3 and len(result["skipped"]) == 2
    books = admin.get("/api/books").get_json()["books"]
    assert sorted(b["total_copies"] for b in books) == [1, 2]
    export = admin.http.get("/api/export/books.csv").get_data(as_text=True)
    assert "'=HYPERLINK(1)" in export  # spreadsheets will show it, not run it
    assert admin.post("/api/books/import", {"csv": "barcode,title\nB1,x\n"}).status_code == 400


def test_all_exports_download(admin, add_book, add_member, issue):
    add_book("C1")
    member = add_member()
    loan = issue(member, "C1").get_json()["loan"]
    admin.post(f"/api/loans/{loan['id']}/return", {"condition": "damaged"})
    for kind in ("loans", "books", "members", "charges"):
        response = admin.http.get(f"/api/export/{kind}.csv")
        assert response.status_code == 200 and response.mimetype == "text/csv"
        assert len(response.get_data(as_text=True).splitlines()) >= 2
    assert admin.get("/api/audit").get_json()["entries"]


def test_isbn_lookup(admin, monkeypatch):
    record = {"ISBN:9780132350884": {"title": "Clean Code", "subtitle": "A Handbook",
                                     "authors": [{"name": "Robert C. Martin"}],
                                     "subjects": [{"name": "Software"}]}}
    monkeypatch.setattr(open_library, "urlopen", lambda *a, **k: io.BytesIO(json.dumps(record).encode()))
    found = admin.get("/api/isbn/978-0-13-235088-4").get_json()
    assert found == {"isbn": "9780132350884", "title": "Clean Code: A Handbook",
                     "author": "Robert C. Martin", "genre": "Software"}
    assert admin.get("/api/isbn/9780132350885").status_code == 400  # bad check digit

    def offline(*a, **k):
        raise OSError("no network")
    monkeypatch.setattr(open_library, "urlopen", offline)
    assert admin.get("/api/isbn/9780132350884").status_code == 502


class FakeSMTP:
    sent = []

    def __init__(self, *a, **k):
        pass

    def starttls(self, **k):
        pass

    def login(self, *a):
        pass

    def send_message(self, message):
        self.sent.append((message["To"], message["Subject"]))

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_reminders_are_sent_once(app, admin, add_book, add_member, issue, age_loan, monkeypatch):
    add_book("C1", title="Due Book")
    add_book("C2", title="Late Book")
    member = add_member(email="m@example.com")
    due = issue(member, "C1").get_json()["loan"]
    late = issue(member, "C2").get_json()["loan"]
    age_loan(due["id"], 13)
    age_loan(late["id"], 16)

    result = admin.post("/api/reminders").get_json()
    assert result["pending"] == 2 and result["sent"] == 0  # email not set up: nothing is marked as sent

    FakeSMTP.sent = []
    monkeypatch.setattr(notify.smtplib, "SMTP", FakeSMTP)
    app.config["SMTP_HOST"] = "smtp.example.com"
    assert admin.post("/api/reminders").get_json()["sent"] == 2
    assert admin.post("/api/reminders").get_json()["sent"] == 0
    assert sorted(subject.split(":")[0].split()[0] for _, subject in FakeSMTP.sent) == ["Due", "Overdue"]


def test_daily_job_needs_the_secret(tmp_path):
    app = make_app(tmp_path, CRON_SECRET="s3cret")
    http = app.test_client()
    assert http.get("/api/cron/daily").status_code == 401
    assert http.get("/api/cron/daily", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert http.get("/api/cron/daily", headers={"Authorization": "Bearer s3cret"}).status_code == 200
    with app.app_context():
        db.engine.dispose()


def test_old_json_data_can_be_imported(app, admin):
    with app.app_context():
        result = import_legacy(ROOT / "data/books.json", ROOT / "data/transactions.json")
        db.session.commit()
    assert result["copies"] == 8 and result["loans"] == 1 and not result["skipped"]
    assert admin.get("/api/books").get_json()["total"] == 8
    assert admin.get("/api/members").get_json()["total"] == 1


def test_sample_books_can_be_seeded(tmp_path):
    app = make_app(tmp_path, SEED_SAMPLE_BOOKS="1")
    assert app.test_client().get("/api/books").get_json()["total"] == 8
    again = create_app({**{k: app.config[k] for k in ("SECRET_KEY",)},
                        "DATABASE_URL": app.config["SQLALCHEMY_DATABASE_URI"], "SEED_SAMPLE_BOOKS": "1"})
    assert again.test_client().get("/api/books").get_json()["total"] == 8
    for application in (app, again):
        with application.app_context():
            db.engine.dispose()


def test_reserve_is_only_offered_when_it_can_work(admin, anonymous, add_book, add_member, issue):
    add_book("C1")

    def reservable():
        return anonymous.get("/api/books").get_json()["books"][0]["reservable"]

    assert reservable() is False  # it is on the shelf
    loan = issue(add_member(), "C1").get_json()["loan"]
    assert reservable() is True
    admin.post(f"/api/loans/{loan['id']}/return", {"condition": "damaged"})
    assert reservable() is False  # the only copy is out of service


def test_fee_settings_reach_the_page_as_numbers(anonymous):
    policy = anonymous.get("/api/auth/session").get_json()["policy"]
    assert (policy["fine_per_day"], policy["damage_fee"], policy["lost_multiplier"]) == (5, 150, 2)


def test_a_mistyped_fee_setting_stops_start_up(tmp_path):
    with pytest.raises(ValueError):
        make_app(tmp_path, FINE_PER_DAY="five")
