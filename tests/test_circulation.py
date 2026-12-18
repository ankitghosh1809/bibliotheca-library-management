"""Lending rules: conditions, limits, fines, payments, renewals and reservations."""

from datetime import date, datetime, timedelta, timezone

import pytest

from library import utils
from library.models import Hold, db


def copy_status(admin, barcode):
    books = admin.get(f"/api/books?q={barcode}").get_json()["books"]
    return next(c["status"] for b in books for c in b["copies"] if c["barcode"] == barcode)


def give_back(admin, barcode, condition="good"):
    loan = admin.get(f"/api/loans/lookup?barcode={barcode}").get_json()["loan"]
    return admin.post(f"/api/loans/{loan['id']}/return", {"condition": condition})


@pytest.mark.parametrize("condition", ["lost", "damaged"])
def test_lost_or_damaged_book_does_not_go_back_on_the_shelf(admin, add_book, add_member, issue, condition):
    add_book("C1")
    first, second = add_member(), add_member()
    issue(first, "C1")
    assert give_back(admin, "C1", condition).status_code == 200
    assert copy_status(admin, "C1") == condition
    assert issue(second, "C1").status_code == 409
    # staff can put it back once it is repaired or found
    copy_id = admin.get("/api/books?q=C1").get_json()["books"][0]["copies"][0]["id"]
    assert admin.patch(f"/api/copies/{copy_id}", {"status": "available"}).status_code == 200
    assert copy_status(admin, "C1") == "available"


def test_returns_go_by_copy_so_namesakes_cannot_be_mixed_up(admin, add_book, add_member, issue):
    add_book("C1")
    add_book("C2", price=350)
    one, two = add_member(name="Rahul Sharma"), add_member(name="Rahul Sharma")
    issue(one, "C1")
    issue(two, "C2")
    result = give_back(admin, "C2", "lost").get_json()
    assert result["loan"]["member"]["member_id"] == two["code"]
    assert result["total"] == 700
    assert admin.get(f"/api/members/{one['id']}").get_json()["unpaid"] == 0
    assert admin.get(f"/api/members/{two['id']}").get_json()["unpaid"] == 700


def test_a_return_cannot_be_recorded_twice(admin, add_book, add_member, issue):
    add_book("C1")
    loan = issue(add_member(), "C1").get_json()["loan"]
    assert admin.post(f"/api/loans/{loan['id']}/return", {"condition": "good"}).status_code == 200
    again = admin.post(f"/api/loans/{loan['id']}/return", {"condition": "lost"})
    assert again.status_code == 409


def test_every_loan_gets_its_own_transaction_id(add_book, add_member, issue):
    add_book("C1")
    add_book("C2")
    add_book("C3")
    member = add_member()
    ids = [issue(member, code).get_json()["loan"]["txn_id"] for code in ("C1", "C2", "C3")]
    assert len(set(ids)) == 3


def test_borrowing_limit(add_book, add_member, issue):
    for n in range(1, 5):
        add_book(f"C{n}")
    member = add_member()
    codes = [issue(member, f"C{n}").status_code for n in range(1, 5)]
    assert codes == [201, 201, 201, 409]


def test_two_copies_of_one_title_cannot_go_to_one_person(add_book, add_member, issue):
    add_book("C1", "C2")
    member = add_member()
    assert issue(member, "C1").status_code == 201
    assert issue(member, "C2").status_code == 409
    assert issue(add_member(), "C2").status_code == 201


def test_overdue_and_unpaid_members_are_blocked(admin, add_book, add_member, issue, age_loan):
    add_book("C1")
    add_book("C2")
    member = add_member()
    loan = issue(member, "C1").get_json()["loan"]
    age_loan(loan["id"], 20)  # 6 days overdue
    blocked = issue(member, "C2")
    assert blocked.status_code == 409 and "overdue" in blocked.get_json()["error"]

    assert give_back(admin, "C1").get_json()["total"] == 30
    blocked = issue(member, "C2")
    assert blocked.status_code == 409 and "unpaid" in blocked.get_json()["error"]

    paid = admin.post(f"/api/members/{member['id']}/payments", {"method": "upi", "reference": "UPI123"})
    assert paid.status_code == 201 and paid.get_json()["payment"]["amount"] == 30
    assert issue(member, "C2").status_code == 201


def test_fine_is_capped_at_the_price_so_reporting_lost_is_never_cheaper(admin, add_book, add_member, issue,
                                                                      age_loan):
    add_book("C1", price=850)
    loan = issue(add_member(), "C1").get_json()["loan"]
    age_loan(loan["id"], 800)
    quote = admin.get(f"/api/loans/{loan['id']}/quote").get_json()["quote"]
    assert quote["good"]["total"] == 850
    assert quote["damaged"]["total"] == 1000
    assert quote["lost"]["total"] == 1700


def test_waiving_needs_an_admin_and_payment_cannot_be_taken_twice(app, admin, add_book, add_member, issue):
    add_book("C1", price=100)
    add_book("C2", price=100)
    member = add_member()
    issue(member, "C1")
    charge = give_back(admin, "C1", "damaged").get_json()["charges"][0]

    staff = admin.post("/api/staff", {"username": "desk", "name": "Desk", "role": "librarian"}).get_json()
    from conftest import Client
    librarian = Client(app).first_login("desk", staff["temporary_password"])
    assert librarian.post(f"/api/charges/{charge['id']}/waive", {"reason": "x"}).status_code == 403
    assert admin.post(f"/api/charges/{charge['id']}/waive", {"reason": "printing fault"}).status_code == 200
    assert admin.post(f"/api/members/{member['id']}/payments", {"method": "cash"}).status_code == 409
    money = admin.get("/api/report").get_json()["money"]
    assert (money["charged"], money["waived"], money["collected"], money["outstanding"]) == (150, 150, 0, 0)


def test_renewal_rules(admin, add_book, add_member, member_client, issue, age_loan):
    book = add_book("C1")
    borrower, record = member_client()
    loan = issue(record, "C1").get_json()["loan"]
    due = date.fromisoformat(loan["due_on"])

    renewed = borrower.post(f"/api/loans/{loan['id']}/renew")
    assert renewed.get_json()["loan"]["due_on"] == (due + timedelta(days=14)).isoformat()
    assert borrower.post(f"/api/loans/{loan['id']}/renew").status_code == 200
    assert borrower.post(f"/api/loans/{loan['id']}/renew").status_code == 409  # limit is 2

    add_book("C2")
    other = issue(record, "C2").get_json()["loan"]
    waiting = add_member()
    admin.post("/api/holds", {"member_id": waiting["code"], "book_id": admin.get(
        "/api/books?q=C2").get_json()["books"][0]["id"]})
    assert "waiting" in borrower.post(f"/api/loans/{other['id']}/renew").get_json()["error"]

    add_book("C3")
    third = issue(record, "C3").get_json()["loan"]
    age_loan(third["id"], 15)
    assert "Overdue" in borrower.post(f"/api/loans/{third['id']}/renew").get_json()["error"]
    assert book["title"]


def test_reservation_queue(app, admin, add_book, add_member, member_client, issue):
    book = add_book("C1")
    holder = add_member()
    first_browser, first = member_client()
    second_browser, second = member_client()

    assert first_browser.post("/api/holds", {"book_id": book["id"]}).status_code == 409  # on the shelf
    issue(holder, "C1")
    assert first_browser.post("/api/holds", {"book_id": book["id"]}).status_code == 201
    assert first_browser.post("/api/holds", {"book_id": book["id"]}).status_code == 409  # duplicate
    assert second_browser.post("/api/holds", {"book_id": book["id"]}).status_code == 201

    returned = give_back(admin, "C1").get_json()
    assert returned["held_for"]["member"]["member_id"] == first["code"]
    assert copy_status(admin, "C1") == "held"
    assert issue(second, "C1").status_code == 409  # not their turn
    assert issue(holder, "C1").status_code == 409

    # the first person never collects it, so it passes down the queue
    with app.app_context():
        hold = db.session.scalar(db.select(Hold).where(Hold.status == "ready"))
        hold.ready_until = utils.today() - timedelta(days=1)
        db.session.commit()
    assert issue(second, "C1").status_code == 201
    assert first_browser.get("/api/me").get_json()["holds"] == []


def test_cancelling_a_ready_reservation_frees_the_copy(admin, add_book, add_member, member_client, issue):
    book = add_book("C1")
    browser, _ = member_client()
    issue(add_member(), "C1")
    hold = browser.post("/api/holds", {"book_id": book["id"]}).get_json()["hold"]
    give_back(admin, "C1")
    assert browser.delete(f"/api/holds/{hold['id']}").status_code == 200
    assert copy_status(admin, "C1") == "available"


def test_a_new_copy_goes_to_the_person_waiting(admin, add_book, add_member, member_client, issue):
    book = add_book("C1")
    browser, _ = member_client()
    issue(add_member(), "C1")
    browser.post("/api/holds", {"book_id": book["id"]})
    admin.post(f"/api/books/{book['id']}/copies", {"barcodes": "C2"})
    assert copy_status(admin, "C2") == "held"
    assert browser.get("/api/me").get_json()["holds"][0]["barcode"] == "C2"


def test_dates_follow_the_library_timezone(app, monkeypatch):
    class JustAfterMidnightInIndia(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 16, 19, 10, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(utils, "datetime", JustAfterMidnightInIndia)
    with app.app_context():
        assert utils.today() == date(2026, 12, 17)  # still the 16th on a UTC server


def test_a_title_on_loan_cannot_be_removed_and_history_survives_removal(admin, add_book, add_member, issue):
    book = add_book("C1")
    issue(add_member(), "C1")
    assert admin.delete(f"/api/books/{book['id']}").status_code == 409
    give_back(admin, "C1")
    assert admin.delete(f"/api/books/{book['id']}").status_code == 200
    assert admin.get("/api/books").get_json()["total"] == 0
    assert admin.get("/api/loans").get_json()["loans"][0]["title"] == book["title"]
