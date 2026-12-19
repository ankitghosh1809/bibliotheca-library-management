"""Holidays and other days the library is shut."""

from datetime import timedelta

from flask import Blueprint, jsonify
from sqlalchemy import select

from ..auth import admin_only, current_user, signed_in
from ..config import WEEKDAYS
from ..models import ClosedDay, db
from ..services import opening
from ..utils import ApiError, clean_date, clean_text, json_body, today

bp = Blueprint("closures", __name__, url_prefix="/api")

HISTORY_DAYS = 30        # the list shows the last month and everything coming up
LOOK_AHEAD_DAYS = 730


def _closed_days() -> dict:
    since = today() - timedelta(days=HISTORY_DAYS)
    rows = db.session.scalars(select(ClosedDay).where(ClosedDay.day >= since).order_by(ClosedDay.day)).all()
    return {"weekly": [WEEKDAYS[day] for day in sorted(opening.weekly_days_off())],
            "days": [{"id": row.id, "day": row.day.isoformat(), "reason": row.reason} for row in rows]}


@bp.get("/closed-days")
@signed_in
def list_closed_days():
    return jsonify(_closed_days())


@bp.post("/closed-days")
@admin_only
def add_closed_days():
    data = json_body()
    first = clean_date(data.get("from"), "First day")
    last = clean_date(data.get("to"), "Last day") if data.get("to") else first
    reason = clean_text(data.get("reason"), "Reason", max_len=100)
    if first < today() - timedelta(days=HISTORY_DAYS):
        raise ApiError(f"The first day can be at most {HISTORY_DAYS} days ago.")
    if last > today() + timedelta(days=LOOK_AHEAD_DAYS):
        raise ApiError("The last day can be at most two years from now.")
    added, already = opening.close_days(first, last, reason, current_user())
    db.session.commit()
    return jsonify(added=added, already_closed=already, **_closed_days()), 201


@bp.delete("/closed-days/<int:closed_day_id>")
@admin_only
def reopen_closed_day(closed_day_id):
    opening.reopen_day(closed_day_id, current_user())
    db.session.commit()
    return jsonify(**_closed_days())
