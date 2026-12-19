"""Closed days: a weekly day off and holidays. Nothing falls due on a closed day and no fine builds up on one."""

from datetime import date, timedelta

import pytest

from conftest import give_back, make_app
from library.config import load_config, parse_weekdays
from library.models import ClosedDay, db
from library.services import notify, opening

ONE_DAY = timedelta(days=1)


# ── The calendar arithmetic, checked against counting day by day ──

def is_open(day, weekly, holidays):
    return day.weekday() not in weekly and day not in holidays


def first_open(day, weekly, holidays):
    while not is_open(day, weekly, holidays):
        day += ONE_DAY
    return day


def last_open(day, weekly, holidays):
    while not is_open(day, weekly, holidays):
        day -= ONE_DAY
    return day


def counted_days_past(due, on, weekly, holidays):
    day, late = first_open(due, weekly, holidays), 0
    while day < on:
        day += ONE_DAY
        late += is_open(day, weekly, holidays)
    return late


HOLIDAYS = [date(2026, 12, 24), date(2026, 12, 25), date(2026, 12, 26),  # Thursday to Saturday
            date(2027, 1, 1),                                            # a Friday
            date(2027, 1, 3),                                            # a Sunday
            date(2027, 1, 12)]
WEEKLY = [set(), {6}, {5, 6}, {0, 3, 6}]  # nothing, Sunday, the weekend, and an odd pattern


@pytest.mark.parametrize("weekly", WEEKLY, ids=["no day off", "sunday", "weekend", "mon thu sun"])
def test_the_calendar_agrees_with_counting_day_by_day(app, weekly):
    days = [date(2026, 12, 14) + timedelta(days=n) for n in range(50)]
    holidays = set(HOLIDAYS)
    with app.app_context():
        app.config["CLOSED_WEEKDAY_SET"] = frozenset(weekly)
        db.session.add_all(ClosedDay(day=day, reason="test") for day in HOLIDAYS)
        db.session.commit()
        opening.forget()
        for due in days:
            assert opening.is_open(due) == is_open(due, weekly, holidays)
            assert opening.next_open_day(due) == first_open(due, weekly, holidays)
            assert opening.previous_open_day(due) == last_open(due, weekly, holidays)
            for on in days:
                late = opening.days_past(due, on)
                assert late == counted_days_past(due, on, weekly, holidays), (due, on)
                # the date a database query uses to find late loans says the same as the count
                assert (late > 0) == (due <= opening.overdue_cutoff(on)), (due, on)


def test_with_no_closed_days_late_means_after_the_due_date(app):
    with app.app_context():
        assert opening.overdue_cutoff(date(2026, 12, 21)) == date(2026, 12, 20)
        assert opening.days_past(date(2026, 12, 20), date(2026, 12, 21)) == 1
        assert opening.days_past(date(2026, 12, 21), date(2026, 12, 21)) == 0


# ── Settings ──

def test_weekly_days_off_are_read_from_names():
    assert parse_weekdays("") == frozenset()
    assert parse_weekdays("sun") == {6}
    assert parse_weekdays("Saturday, Sunday") == {5, 6}
    assert parse_weekdays("sat sun fri") == {4, 5, 6}


def test_a_mistyped_day_stops_start_up_rather_than_a_return_at_the_desk():
    with pytest.raises(ValueError, match="funday"):
        load_config({"CLOSED_WEEKDAYS": "funday"})
    with pytest.raises(ValueError, match="every day"):
        load_config({"CLOSED_WEEKDAYS": "mon tue wed thu fri sat sun"})


def test_the_page_is_told_about_the_days_off(tmp_path):
    app = make_app(tmp_path, CLOSED_WEEKDAYS="Saturday, sun", UNDO_HOURS="6")
    try:
        policy = app.test_client().get("/api/auth/session").get_json()["policy"]
        assert policy["closed_weekdays"] == ["Saturday", "Sunday"]
        assert policy["undo_hours"] == 6
    finally:
        with app.app_context():
            db.session.remove()
            db.engine.dispose()


# ── Through the desk ──

@pytest.fixture
def weekend_app(tmp_path):
    app = make_app(tmp_path, CLOSED_WEEKDAYS="sat,sun")
    yield app
    with app.app_context():
        db.session.remove()
        db.engine.dispose()


@pytest.fixture
def sunday_app(tmp_path):
    app = make_app(tmp_path, CLOSED_WEEKDAYS="sun")
    yield app
    with app.app_context():
        db.session.remove()
        db.engine.dispose()


def sign_in_admin(app):
    from conftest import ADMIN_FIRST_PASSWORD, Client
    return Client(app).first_login("admin", ADMIN_FIRST_PASSWORD)


def only_loan(admin, member):
    return admin.get(f"/api/desk/member/{member['code']}").get_json()["loans"][0]


def test_a_due_date_on_a_day_off_means_the_next_open_day(sunday_app, clock):
    clock.set(2026, 12, 6)  # a Sunday: fourteen days on is a Sunday again
    admin = sign_in_admin(sunday_app)
    admin.post("/api/books", {"title": "T", "author": "A", "genre": "G", "price": 100, "barcodes": ["C1"]})
    member = admin.post("/api/members", {"member_id": "M1", "name": "M"}).get_json()
    loan = admin.post("/api/issue", {"member_id": "M1", "barcode": "C1"}).get_json()["loan"]
    assert loan["due_on"] == "2026-12-21"  # Monday, not Sunday 20th
    assert member["member"]["member_id"] == "M1"


def test_a_weekend_does_not_count_as_late(weekend_app, clock):
    clock.set(2026, 12, 4)  # Friday
    admin = sign_in_admin(weekend_app)
    for barcode in ("C1", "C2"):
        admin.post("/api/books", {"title": f"T{barcode}", "author": "A", "genre": "G", "price": 850,
                                  "barcodes": [barcode]})
    admin.post("/api/members", {"member_id": "M1", "name": "M"})
    member = {"code": "M1"}
    loan = admin.post("/api/issue", {"member_id": "M1", "barcode": "C1"}).get_json()["loan"]
    assert loan["due_on"] == "2026-12-18"  # Friday

    clock.set(2026, 12, 19)  # Saturday: the library is shut, so nothing is late yet
    assert only_loan(admin, member)["overdue_days"] == 0
    assert admin.get("/api/desk/member/M1").get_json()["blocks"] == []
    assert admin.get("/api/loans?status=overdue").get_json()["total"] == 0
    assert admin.get("/api/report").get_json()["overdue"] == []
    assert admin.get(f"/api/loans/{loan['id']}/quote").get_json()["quote"]["good"]["total"] == 0
    assert admin.post("/api/issue", {"member_id": "M1", "barcode": "C2"}).status_code == 201  # still may borrow

    clock.set(2026, 12, 21)  # Monday: one open day since it fell due, not three
    assert only_loan(admin, member)["overdue_days"] == 1
    assert admin.get("/api/loans?status=overdue").get_json()["total"] == 1
    assert admin.get("/api/report").get_json()["money"]["accruing"] == 5
    assert admin.get(f"/api/loans/{loan['id']}/quote").get_json()["quote"]["good"]["total"] == 5
    assert give_back(admin, "C1").get_json()["total"] == 5


def test_a_holiday_moves_the_due_date_and_taking_it_away_puts_it_back(app, admin, add_book, add_member, issue, clock):
    add_book("C1")
    member = add_member()
    assert issue(member, "C1").get_json()["loan"]["due_on"] == "2026-12-21"  # Monday

    closed = admin.post("/api/closed-days", {"from": "2026-12-21", "reason": "Staff training"})
    assert closed.status_code == 201
    holiday_id = closed.get_json()["days"][0]["id"]
    assert only_loan(admin, member)["due_on"] == "2026-12-22"

    clock.set(2026, 12, 22)  # the new due date: not late
    assert only_loan(admin, member)["overdue_days"] == 0
    clock.set(2026, 12, 23)
    assert only_loan(admin, member)["overdue_days"] == 1

    assert admin.delete(f"/api/closed-days/{holiday_id}").status_code == 200
    assert only_loan(admin, member)["due_on"] == "2026-12-21"
    assert only_loan(admin, member)["overdue_days"] == 2


def test_a_holiday_added_afterwards_shortens_a_late_count(admin, add_book, add_member, issue, clock):
    add_book("C1", price=850)
    member = add_member()
    issue(member, "C1")  # due Monday 21 December
    clock.set(2026, 12, 28)
    assert only_loan(admin, member)["overdue_days"] == 7
    assert admin.post("/api/closed-days", {"from": "2026-12-24", "to": "2026-12-26", "reason": "Christmas"}
                      ).status_code == 201
    loan = only_loan(admin, member)
    assert loan["overdue_days"] == 4 and loan["fine_so_far"] == 20
    assert give_back(admin, "C1").get_json()["total"] == 20


def test_renewing_counts_from_the_real_due_date(sunday_app, clock):
    admin = sign_in_admin(sunday_app)
    admin.post("/api/books", {"title": "T", "author": "A", "genre": "G", "price": 100, "barcodes": ["C1"]})
    admin.post("/api/members", {"member_id": "M1", "name": "M"})
    loan = admin.post("/api/issue", {"member_id": "M1", "barcode": "C1"}).get_json()["loan"]
    assert loan["due_on"] == "2026-12-21"
    # the library later closes that day too; the book is then due on the 22nd and a renewal adds 14 to that
    admin.post("/api/closed-days", {"from": "2026-12-21", "reason": "Training"})
    renewed = admin.post(f"/api/loans/{loan['id']}/renew").get_json()["loan"]
    assert renewed["due_on"] == "2027-01-05"


def test_a_reserved_copy_is_kept_through_the_next_open_day(sunday_app, clock):
    admin = sign_in_admin(sunday_app)
    book = admin.post("/api/books", {"title": "T", "author": "A", "genre": "G", "price": 100,
                                     "barcodes": ["C1"]}).get_json()["book"]
    for code in ("HOLDER", "WAITING", "OTHER"):
        admin.post("/api/members", {"member_id": code, "name": code})
    admin.post("/api/issue", {"member_id": "HOLDER", "barcode": "C1"})
    admin.post("/api/holds", {"member_id": "WAITING", "book_id": book["id"]})

    clock.set(2026, 12, 10)  # Thursday: three days is Sunday, so the copy is kept until Monday
    returned = give_back(admin, "C1").get_json()
    assert returned["held_for"]["ready_until"] == "2026-12-14"

    clock.set(2026, 12, 14, 20, 0)  # Monday evening: still theirs
    assert admin.post("/api/issue", {"member_id": "OTHER", "barcode": "C1"}).status_code == 409
    clock.set(2026, 12, 15)  # Tuesday: it was not collected, so anyone may have it
    assert admin.post("/api/issue", {"member_id": "OTHER", "barcode": "C1"}).status_code == 201


def test_no_reminder_goes_out_for_a_weekend(weekend_app, clock):
    admin = sign_in_admin(weekend_app)
    admin.post("/api/books", {"title": "Dune", "author": "A", "genre": "G", "price": 100, "barcodes": ["C1"]})
    admin.post("/api/members", {"member_id": "M1", "name": "Mira", "email": "mira@example.com"})
    clock.set(2026, 12, 4)
    admin.post("/api/issue", {"member_id": "M1", "barcode": "C1"})  # due Friday 18th

    def subjects():
        with weekend_app.app_context():
            return [message[2] for message in notify._pending()]

    clock.set(2026, 12, 15)
    assert subjects() == []  # not yet near: reminders start two days ahead
    clock.set(2026, 12, 17)
    assert subjects() == ["Due 18 Dec: Dune"]
    clock.set(2026, 12, 19)  # Saturday: the library is shut, so it is not overdue
    assert subjects() == []
    clock.set(2026, 12, 21)  # Monday
    assert subjects() == ["Overdue: Dune"]


# ── The administrator's list ──

def test_everyone_may_look_but_only_an_administrator_may_change_the_list(admin, librarian, member_client):
    reader, _ = member_client()
    assert reader.get("/api/closed-days").status_code == 200
    assert librarian.get("/api/closed-days").status_code == 200
    anonymous = admin.http.application.test_client()
    assert anonymous.get("/api/closed-days").status_code == 401

    assert librarian.post("/api/closed-days", {"from": "2026-12-25", "reason": "Christmas"}).status_code == 403
    created = admin.post("/api/closed-days", {"from": "2026-12-25", "reason": "Christmas"})
    assert created.status_code == 201
    day_id = created.get_json()["days"][0]["id"]
    assert librarian.delete(f"/api/closed-days/{day_id}").status_code == 403
    assert reader.delete(f"/api/closed-days/{day_id}").status_code == 403
    assert admin.delete(f"/api/closed-days/{day_id}").status_code == 200
    assert admin.delete(f"/api/closed-days/{day_id}").status_code == 404
    actions = [e["action"] for e in admin.get("/api/audit").get_json()["entries"]]
    assert "close days" in actions and "reopen day" in actions


def test_a_range_of_days_is_closed_in_one_go_and_repeats_are_skipped(admin, clock):
    first = admin.post("/api/closed-days", {"from": "2026-12-24", "to": "2026-12-26", "reason": "Christmas"})
    assert first.status_code == 201
    assert (first.get_json()["added"], first.get_json()["already_closed"]) == (3, 0)
    again = admin.post("/api/closed-days", {"from": "2026-12-25", "to": "2026-12-27", "reason": "Christmas break"})
    assert (again.get_json()["added"], again.get_json()["already_closed"]) == (1, 2)
    days = admin.get("/api/closed-days").get_json()["days"]
    assert [d["day"] for d in days] == ["2026-12-24", "2026-12-25", "2026-12-26", "2026-12-27"]
    assert days[1]["reason"] == "Christmas"  # the first reason stays


@pytest.mark.parametrize("body, message", [
    ({"reason": "x"}, "First day"),
    ({"from": "25/12/2026", "reason": "x"}, "date"),
    ({"from": "2026-02-30", "reason": "x"}, "real date"),
    ({"from": "2026-12-25"}, "Reason"),
    ({"from": "2026-12-25", "reason": "  "}, "Reason"),
    ({"from": "2026-12-25", "reason": "x" * 101}, "100"),
    ({"from": "2026-12-26", "to": "2026-12-25", "reason": "x"}, "before"),
    ({"from": "2026-12-07", "to": "2027-12-31", "reason": "x"}, "at a time"),
    ({"from": "2026-10-01", "reason": "x"}, "days ago"),
    ({"from": "2026-12-25", "to": "2029-01-01", "reason": "x"}, "two years"),
    ({"from": 20261225, "reason": "x"}, "date"),
])
def test_closed_days_must_make_sense(admin, clock, body, message):
    response = admin.post("/api/closed-days", body)
    assert response.status_code == 400, response.get_json()
    assert message in response.get_json()["error"]


def test_the_list_shows_the_last_month_and_what_is_coming(app, admin, clock):
    with app.app_context():
        db.session.add_all([ClosedDay(day=date(2026, 10, 25), reason="long ago"),
                            ClosedDay(day=date(2026, 11, 20), reason="a few weeks ago")])
        db.session.commit()
    admin.post("/api/closed-days", {"from": "2026-12-25", "reason": "Christmas"})
    listed = admin.get("/api/closed-days").get_json()
    assert [d["reason"] for d in listed["days"]] == ["a few weeks ago", "Christmas"]
    assert listed["weekly"] == []
