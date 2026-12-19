"""Putting mistakes right: undo a return, void a receipt, change a due date."""

import pytest

from conftest import copy_status, give_back
from library.models import Loan, db


def undo(browser, loan_id):
    return browser.post(f"/api/loans/{loan_id}/undo-return")


def account(admin, member):
    return admin.get(f"/api/members/{member['id']}").get_json()


def audit_actions(admin):
    return [entry["action"] for entry in admin.get("/api/audit").get_json()["entries"]]


def money(admin):
    return admin.get("/api/report").get_json()["money"]


def pay(admin, member, **extra):
    response = admin.post(f"/api/members/{member['id']}/payments", {"method": "cash", **extra})
    assert response.status_code == 201, response.get_json()
    return response.get_json()["payment"]


# ── Undo a return ──────────────────────────────────────────────

def test_undoing_a_return_puts_the_book_back_and_cancels_its_charges(admin, add_book, add_member, issue, age_loan):
    add_book("C1", price=850)
    member = add_member()
    loan = issue(member, "C1").get_json()["loan"]
    age_loan(loan["id"], 20)  # six days late
    assert give_back(admin, "C1").get_json()["total"] == 30
    assert account(admin, member)["unpaid"] == 30

    undone = undo(admin, loan["id"])
    assert undone.status_code == 200
    assert undone.get_json()["loan"]["returned_on"] is None
    assert copy_status(admin, "C1") == "on_loan"
    after = account(admin, member)
    assert after["unpaid"] == 0
    assert [l["barcode"] for l in after["loans"]] == ["C1"]
    assert [c["status"] for c in after["charges"]] == ["void"]
    assert "undo return" in audit_actions(admin)

    # returning it for real charges the fine once, not twice
    assert give_back(admin, "C1").get_json()["total"] == 30
    figures = money(admin)
    assert (figures["charged"], figures["outstanding"]) == (30, 30)


def test_undoing_a_return_keeps_the_queue_in_order(admin, add_book, add_member, member_client, issue):
    book = add_book("C1")
    holder = add_member()
    first_browser, first = member_client()
    second_browser, _ = member_client()
    loan = issue(holder, "C1").get_json()["loan"]
    assert first_browser.post("/api/holds", {"book_id": book["id"]}).status_code == 201
    assert second_browser.post("/api/holds", {"book_id": book["id"]}).status_code == 201
    returned = give_back(admin, "C1").get_json()
    assert returned["held_for"]["member"]["member_id"] == first["code"]
    assert copy_status(admin, "C1") == "held"

    assert undo(admin, loan["id"]).status_code == 200
    assert copy_status(admin, "C1") == "on_loan"
    hold = first_browser.get("/api/me").get_json()["holds"][0]
    assert hold["status"] == "waiting" and hold["barcode"] is None

    again = give_back(admin, "C1").get_json()  # still first in line
    assert again["held_for"]["member"]["member_id"] == first["code"]


def test_a_return_cannot_be_undone_once_the_copy_has_been_lent_again(admin, add_book, add_member, issue):
    add_book("C1")
    first, second = add_member(), add_member()
    earlier = issue(first, "C1").get_json()["loan"]
    give_back(admin, "C1")
    issue(second, "C1")
    refused = undo(admin, earlier["id"])
    assert refused.status_code == 409 and "lent again" in refused.get_json()["error"]
    assert copy_status(admin, "C1") == "on_loan"


def test_a_damaged_or_lost_return_can_be_undone_until_the_copy_is_handled(admin, add_book, add_member, issue):
    add_book("C1", price=100)
    add_book("C2", price=100)
    member = add_member()
    damaged = issue(member, "C1").get_json()["loan"]
    lost = issue(member, "C2").get_json()["loan"]
    assert give_back(admin, "C1", "damaged").get_json()["total"] == 150
    assert give_back(admin, "C2", "lost").get_json()["total"] == 200

    copy_id = admin.get("/api/books?q=C2").get_json()["books"][0]["copies"][0]["id"]
    assert admin.patch(f"/api/copies/{copy_id}", {"status": "available"}).status_code == 200  # it turned up
    refused = undo(admin, lost["id"])
    assert refused.status_code == 409 and "available" in refused.get_json()["error"]

    assert undo(admin, damaged["id"]).status_code == 200
    assert copy_status(admin, "C1") == "on_loan"
    assert account(admin, member)["unpaid"] == 200  # only the other book's charge is left


def test_a_return_that_was_paid_for_needs_its_receipt_voided_first(admin, add_book, add_member, issue):
    add_book("C1", price=100)
    member = add_member()
    loan = issue(member, "C1").get_json()["loan"]
    give_back(admin, "C1", "damaged")
    receipt = pay(admin, member)

    refused = undo(admin, loan["id"])
    assert refused.status_code == 409 and receipt["receipt_no"] in refused.get_json()["error"]
    assert copy_status(admin, "C1") == "damaged"

    assert admin.post(f"/api/payments/{receipt['id']}/void", {"reason": "entered on the wrong day"}).status_code == 200
    assert undo(admin, loan["id"]).status_code == 200
    after = account(admin, member)
    assert after["unpaid"] == 0 and [c["status"] for c in after["charges"]] == ["void"]


def test_waived_charges_are_cancelled_with_the_return(admin, add_book, add_member, issue):
    add_book("C1", price=100)
    member = add_member()
    loan = issue(member, "C1").get_json()["loan"]
    charge = give_back(admin, "C1", "damaged").get_json()["charges"][0]
    assert admin.post(f"/api/charges/{charge['id']}/waive", {"reason": "first offence"}).status_code == 200
    assert undo(admin, loan["id"]).status_code == 200
    assert [c["status"] for c in account(admin, member)["charges"]] == ["void"]
    figures = money(admin)
    assert (figures["charged"], figures["waived"], figures["outstanding"]) == (0, 0, 0)


def test_a_librarian_can_undo_for_a_day_and_an_administrator_any_time(admin, librarian, add_book, add_member, issue,
                                                                      clock):
    add_book("C1")
    add_book("C2")
    member = add_member()
    first = issue(member, "C1").get_json()["loan"]
    second = issue(member, "C2").get_json()["loan"]
    give_back(admin, "C1")
    give_back(admin, "C2")

    clock.advance(hours=23)
    assert undo(librarian, first["id"]).status_code == 200
    clock.advance(hours=2)  # 25 hours after the return
    refused = undo(librarian, second["id"])
    assert refused.status_code == 403 and "administrator" in refused.get_json()["error"]
    assert undo(admin, second["id"]).status_code == 200


def test_returns_from_before_this_feature_can_only_be_undone_by_an_administrator(app, admin, librarian, add_book,
                                                                                add_member, issue):
    add_book("C1")
    loan = issue(add_member(), "C1").get_json()["loan"]
    give_back(admin, "C1")
    with app.app_context():
        db.session.get(Loan, loan["id"]).returned_at = None  # as if returned by the first release
        db.session.commit()
    assert undo(librarian, loan["id"]).status_code == 403
    assert undo(admin, loan["id"]).status_code == 200


def test_the_undo_window_can_be_set_to_nothing(tmp_path, clock):
    from conftest import ADMIN_FIRST_PASSWORD, Client, make_app
    app = make_app(tmp_path, UNDO_HOURS="0")
    try:
        admin = Client(app).first_login("admin", ADMIN_FIRST_PASSWORD)
        staff = admin.post("/api/staff", {"username": "desk", "name": "D", "role": "librarian"}).get_json()
        desk = Client(app).first_login("desk", staff["temporary_password"])
        admin.post("/api/books", {"title": "T", "author": "A", "genre": "G", "price": 1, "barcodes": ["C1"]})
        admin.post("/api/members", {"member_id": "M1", "name": "M"})
        loan = admin.post("/api/issue", {"member_id": "M1", "barcode": "C1"}).get_json()["loan"]
        give_back(admin, "C1")
        refused = undo(desk, loan["id"])
        assert refused.status_code == 403 and refused.get_json()["error"].endswith("return.")
        assert undo(admin, loan["id"]).status_code == 200
    finally:
        with app.app_context():
            db.session.remove()
            db.engine.dispose()


def test_only_staff_can_undo_and_only_a_return(admin, add_book, add_member, member_client, anonymous, issue):
    add_book("C1")
    borrower, record = member_client()
    loan = issue(record, "C1").get_json()["loan"]
    assert undo(borrower, loan["id"]).status_code == 403
    assert undo(anonymous, loan["id"]).status_code == 401
    still_out = undo(admin, loan["id"])
    assert still_out.status_code == 409 and "still on loan" in still_out.get_json()["error"]
    assert undo(admin, 99999).status_code == 404


def test_staff_are_told_which_returns_can_still_be_undone(admin, librarian, add_book, add_member, member_client,
                                                          issue, clock):
    add_book("C1")
    add_book("C2")
    browser, member = member_client()
    issue(member, "C1")
    give_back(admin, "C1")
    issue(member, "C2")
    give_back(admin, "C2")
    issue(add_member(), "C2")  # C2 goes out again, so its earlier return is final

    def flags(viewer):
        history = viewer.get(f"/api/members/{member['id']}").get_json()["history"]
        return {loan["barcode"]: loan["can_undo"] for loan in history}

    assert flags(librarian) == {"C1": True, "C2": False}
    assert flags(admin) == {"C1": True, "C2": False}
    clock.advance(hours=30)
    assert flags(librarian) == {"C1": False, "C2": False}
    assert flags(admin) == {"C1": True, "C2": False}
    assert all("can_undo" not in loan for loan in browser.get("/api/me").get_json()["history"])


# ── Void a receipt ─────────────────────────────────────────────

def test_voiding_a_receipt_makes_the_charges_owed_again(admin, add_book, add_member, issue):
    add_book("C1", price=100)
    member = add_member()
    issue(member, "C1")
    give_back(admin, "C1", "damaged")  # ₹150
    receipt = pay(admin, member, method="upi", reference="UTR123")
    assert account(admin, member)["unpaid"] == 0
    figures = money(admin)
    assert (figures["collected"], figures["voided"]) == (150, 0)

    voided = admin.post(f"/api/payments/{receipt['id']}/void", {"reason": "Wrong member"})
    assert voided.status_code == 200
    body = voided.get_json()["payment"]
    assert body["voided"] is True and body["void_reason"] == "Wrong member" and body["voided_at"]
    after = account(admin, member)
    assert after["unpaid"] == 150
    assert [(p["receipt_no"], p["voided"]) for p in after["payments"]] == [(receipt["receipt_no"], True)]
    figures = money(admin)
    assert (figures["charged"], figures["collected"], figures["voided"], figures["outstanding"]) == (150, 0, 150, 150)
    assert "void payment" in audit_actions(admin)

    again = pay(admin, member)  # the money is taken properly this time
    assert again["receipt_no"] != receipt["receipt_no"]
    figures = money(admin)
    assert (figures["collected"], figures["voided"], figures["outstanding"]) == (150, 150, 0)
    assert figures["charged"] == figures["collected"] + figures["waived"] + figures["outstanding"]


def test_only_an_administrator_can_void_a_receipt_and_only_once(admin, librarian, add_book, add_member, issue):
    add_book("C1", price=100)
    member = add_member()
    issue(member, "C1")
    give_back(admin, "C1", "damaged")
    receipt = pay(admin, member)
    url = f"/api/payments/{receipt['id']}/void"

    assert librarian.post(url, {"reason": "x"}).status_code == 403
    assert admin.post(url, {}).status_code == 400
    assert admin.post(url, {"reason": "   "}).status_code == 400
    assert admin.post(url, {"reason": "x" * 151}).status_code == 400
    assert admin.post("/api/payments/99999/void", {"reason": "x"}).status_code == 404
    assert admin.post(url, {"reason": "typo"}).status_code == 200
    again = admin.post(url, {"reason": "typo"})
    assert again.status_code == 409 and "already" in again.get_json()["error"]
    assert account(admin, member)["unpaid"] == 150  # not 300


# ── Change a due date ──────────────────────────────────────────

@pytest.fixture
def open_loan(admin, add_book, add_member, issue, clock):
    """A loan issued on Monday 7 December 2026, due Monday 21 December."""
    add_book("C1")
    member = add_member()
    return issue(member, "C1").get_json()["loan"], member


def change_due(browser, loan, day, reason="Member asked"):
    return browser.patch(f"/api/loans/{loan['id']}/due", {"due_on": day, "reason": reason})


def test_a_librarian_can_move_a_due_date(admin, librarian, open_loan):
    loan, _ = open_loan
    assert loan["due_on"] == "2026-12-21"
    moved = change_due(librarian, loan, "2026-12-28", "Member is unwell")
    assert moved.status_code == 200
    assert moved.get_json()["loan"]["due_on"] == "2026-12-28"
    assert moved.get_json()["moved_to_open_day"] is False
    assert "due date" in audit_actions(admin)
    detail = next(e["detail"] for e in admin.get("/api/audit").get_json()["entries"] if e["action"] == "due date")
    assert "2026-12-21 to 2026-12-28" in detail and "Member is unwell" in detail


def test_a_date_on_a_closed_day_moves_to_the_next_open_day(admin, librarian, open_loan):
    loan, _ = open_loan
    admin.post("/api/closed-days", {"from": "2026-12-25", "reason": "Christmas"})
    moved = change_due(librarian, loan, "2026-12-25")
    assert moved.status_code == 200
    assert moved.get_json()["loan"]["due_on"] == "2026-12-26"
    assert moved.get_json()["moved_to_open_day"] is True


@pytest.mark.parametrize("body, status, message", [
    ({"due_on": "2026-12-28"}, 400, "Reason"),
    ({"due_on": "2026-12-28", "reason": "x" * 121}, 400, "120"),
    ({"reason": "x"}, 400, "date"),
    ({"due_on": "tomorrow", "reason": "x"}, 400, "date"),
    ({"due_on": "2026-12-21", "reason": "x"}, 409, "already due"),
    ({"due_on": "2026-12-06", "reason": "x"}, 403, "in the past"),
    ({"due_on": "2027-12-08", "reason": "x"}, 400, "a year"),
])
def test_due_date_changes_must_make_sense(librarian, open_loan, body, status, message):
    loan, _ = open_loan
    response = librarian.patch(f"/api/loans/{loan['id']}/due", body)
    assert response.status_code == status, response.get_json()
    assert message in response.get_json()["error"]


def test_a_due_date_cannot_come_before_the_book_was_issued(admin, open_loan):
    loan, _ = open_loan
    response = change_due(admin, loan, "2026-12-06")
    assert response.status_code == 400 and "issued" in response.get_json()["error"]


def test_an_overdue_loan_needs_an_administrator(admin, librarian, open_loan, age_loan):
    loan, _ = open_loan
    age_loan(loan["id"], 20)  # due on 1 December, six days ago
    refused = change_due(librarian, loan, "2026-12-30")
    assert refused.status_code == 403 and "administrator" in refused.get_json()["error"]
    allowed = change_due(admin, loan, "2026-12-30")
    assert allowed.status_code == 200 and allowed.get_json()["loan"]["overdue_days"] == 0


def test_an_administrator_can_set_a_date_in_the_past_and_the_fine_follows(admin, open_loan, age_loan):
    loan, _ = open_loan
    age_loan(loan["id"], 5)  # issued 2 December
    assert change_due(admin, loan, "2026-12-04").status_code == 200  # three days ago
    assert give_back(admin, "C1").get_json()["total"] == 15


def test_a_returned_book_has_no_due_date_to_change(admin, open_loan):
    loan, _ = open_loan
    give_back(admin, "C1")
    assert change_due(admin, loan, "2026-12-28").status_code == 409
    assert admin.patch("/api/loans/99999/due", {"due_on": "2026-12-28", "reason": "x"}).status_code == 404


def test_members_cannot_change_due_dates(member_client, add_book, issue, open_loan):
    loan, _ = open_loan
    browser, _ = member_client()
    assert change_due(browser, loan, "2026-12-28").status_code == 403
