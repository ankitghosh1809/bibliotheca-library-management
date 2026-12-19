"""Which days the library is open.

A closed day never counts as a late day, and a book can't fall due on one: a due date that lands
on a closed day means the next open day. The weekly days off come from CLOSED_WEEKDAYS; holidays
are rows in the closed_days table, added by an administrator.

Stored dates are never rewritten when a holiday is added or removed. They are read through
`next_open_day`, so removing a holiday by mistake puts every due date back where it was.
"""

from bisect import bisect_right
from datetime import date, timedelta

from flask import current_app, g
from sqlalchemy import select

from ..models import ClosedDay, User, audit, db
from ..utils import ApiError

ONE_DAY = timedelta(days=1)
MAX_CLOSURE_DAYS = 366  # in one go
_SEARCH_LIMIT = 4000    # days; far more than anyone closes in a row. It only stops a loop that could never end.


def forget() -> None:
    """Drop the list read earlier in this request (call it after changing closed_days)."""
    g.pop("closed_days", None)


def _holidays() -> tuple[tuple[date, ...], frozenset[date]]:
    """Every holiday, sorted, read once per request."""
    cached = g.get("closed_days")
    if cached is None:
        dates = tuple(db.session.scalars(select(ClosedDay.day).order_by(ClosedDay.day)))
        cached = g.closed_days = (dates, frozenset(dates))
    return cached


def weekly_days_off() -> frozenset[int]:
    return current_app.config["CLOSED_WEEKDAY_SET"]


def is_open(day: date) -> bool:
    return day.weekday() not in weekly_days_off() and day not in _holidays()[1]


def next_open_day(day: date) -> date:
    """`day` itself if the library is open then, otherwise the first open day after it."""
    for _ in range(_SEARCH_LIMIT):
        if is_open(day):
            return day
        day += ONE_DAY
    return day


def previous_open_day(day: date) -> date:
    """`day` itself if the library is open then, otherwise the last open day before it."""
    for _ in range(_SEARCH_LIMIT):
        if is_open(day):
            return day
        day -= ONE_DAY
    return day


def open_days_after(start: date, end: date) -> int:
    """How many open days there are after `start`, up to and including `end`."""
    total = (end - start).days
    if total <= 0:
        return 0
    weekly = weekly_days_off()
    # every run of seven days holds each weekday once, so only the last few days need a look
    closed = len(weekly) * (total // 7)
    closed += sum(1 for back in range(total % 7) if (end - timedelta(days=back)).weekday() in weekly)
    dates = _holidays()[0]
    closed += sum(1 for d in dates[bisect_right(dates, start):bisect_right(dates, end)]
                  if d.weekday() not in weekly)  # a holiday on a day off is already counted
    return total - closed


def days_past(due: date, on: date) -> int:
    """How many open days late something due on `due` is, on the day `on`."""
    return open_days_after(next_open_day(due), on)


def overdue_cutoff(on: date) -> date:
    """Anything due on or before this date is late on the day `on`.

    It matches `days_past(due, on) > 0` exactly, so a database query can use it to find late loans
    and stale reservations. With no closed days it is simply yesterday.
    """
    latest_open = previous_open_day(on)
    return previous_open_day(latest_open - ONE_DAY)


# ── Holidays (administrators) ─────────────────────────────────

def close_days(start: date, end: date, reason: str, admin: User) -> tuple[int, int]:
    """Close every date from `start` to `end`. Returns how many were added and how many were closed already."""
    if end < start:
        raise ApiError("The last day can't be before the first.")
    if (end - start).days + 1 > MAX_CLOSURE_DAYS:
        raise ApiError(f"Close at most {MAX_CLOSURE_DAYS} days at a time.")
    wanted = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    existing = set(db.session.scalars(select(ClosedDay.day).where(ClosedDay.day.between(start, end))))
    new = [day for day in wanted if day not in existing]
    db.session.add_all(ClosedDay(day=day, reason=reason, created_by=admin.id) for day in new)
    db.session.flush()
    forget()
    first, last = (start.isoformat(), end.isoformat())
    audit("close days", f"{first if first == last else first + ' to ' + last}: {reason} ({len(new)} added)", admin)
    return len(new), len(wanted) - len(new)


def reopen_day(closed_day_id: int, admin: User) -> None:
    row = db.session.get(ClosedDay, closed_day_id)
    if row is None:
        raise ApiError("That closed day was not found.", 404)
    db.session.delete(row)
    db.session.flush()
    forget()
    audit("reopen day", f"{row.day}: {row.reason}", admin)
