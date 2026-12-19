"""Reports, CSV exports, the audit log and the daily job."""

import csv
import hmac
import io

from flask import Blueprint, Response, current_app, jsonify, request
from sqlalchemy import func, select

from ..auth import admin_only, current_user, staff_only
from ..models import AuditEntry, Book, Charge, Copy, Loan, Payment, User, db
from ..serializers import loan_json, local_time
from ..services import opening
from ..services.circulation import due_date, overdue_fine
from ..services.notify import send_reminders
from ..utils import ApiError, csv_safe, receipt_no, rupees, today

bp = Blueprint("reports", __name__, url_prefix="/api")


def _sum(column, *conditions) -> int:
    return db.session.scalar(select(func.coalesce(func.sum(column), 0)).where(*conditions))


@bp.get("/report")
@staff_only
def report():
    copies = dict(db.session.execute(
        select(Copy.status, func.count()).join(Book).where(Book.archived.is_(False)).group_by(Copy.status)).all())
    overdue = db.session.scalars(
        select(Loan).where(Loan.returned_on.is_(None), Loan.due_on <= opening.overdue_cutoff(today()))
        .order_by(Loan.due_on)).all()
    popular = db.session.execute(
        select(Book.title, Book.author, func.count(Loan.id).label("loans"))
        .join(Copy, Copy.book_id == Book.id).join(Loan, Loan.copy_id == Copy.id)
        .group_by(Book.id, Book.title, Book.author).order_by(func.count(Loan.id).desc(), Book.title).limit(5)).all()
    return jsonify(
        stock={
            "titles": db.session.scalar(select(func.count(Book.id)).where(Book.archived.is_(False))),
            "copies": sum(n for status, n in copies.items() if status != "withdrawn"),
            **{status: copies.get(status, 0) for status in ("available", "on_loan", "held", "damaged", "lost")},
        },
        members=db.session.scalar(
            select(func.count(User.id)).where(User.role == "member", User.active.is_(True))),
        money={
            "charged": rupees(_sum(Charge.amount_paise, Charge.status != "void")),
            "collected": rupees(_sum(Payment.amount_paise, Payment.voided_at.is_(None))),
            "voided": rupees(_sum(Payment.amount_paise, Payment.voided_at.is_not(None))),
            "waived": rupees(_sum(Charge.amount_paise, Charge.status == "waived")),
            "outstanding": rupees(_sum(Charge.amount_paise, Charge.status == "unpaid")),
            "accruing": rupees(sum(overdue_fine(loan, loan.copy.book.price_paise) for loan in overdue)),
        },
        overdue=[loan_json(loan, with_member=True) for loan in overdue[:200]],
        popular=[{"title": t, "author": a, "loans": n} for t, a, n in popular],
    )


# ── CSV export ────────────────────────────────────────────────

def _loans_rows():
    yield ["txn_id", "barcode", "title", "member_id", "name", "issued_on", "due_on", "returned_on", "outcome"]
    for loan in db.session.scalars(select(Loan).order_by(Loan.id)):
        yield [f"TXN-{loan.id:06d}", loan.copy.barcode, loan.copy.book.title, loan.member.code, loan.member.name,
               loan.issued_on, loan.due_on if loan.returned_on else due_date(loan), loan.returned_on, loan.outcome]


def _books_rows():
    yield ["barcode", "title", "author", "genre", "price", "isbn", "status"]
    for copy in db.session.scalars(select(Copy).order_by(Copy.barcode)):
        book = copy.book
        yield [copy.barcode, book.title, book.author, book.genre, rupees(book.price_paise), book.isbn, copy.status]


def _members_rows():
    yield ["member_id", "name", "email", "active"]
    for user in db.session.scalars(select(User).where(User.role == "member").order_by(User.code)):
        yield [user.code, user.name, user.email, "yes" if user.active else "no"]


def _charges_rows():
    yield ["member_id", "name", "title", "kind", "amount", "status", "created_on", "settled_on", "receipt", "reason"]
    for charge in db.session.scalars(select(Charge).order_by(Charge.id)):
        yield [charge.member.code, charge.member.name, charge.loan.copy.book.title, charge.kind,
               rupees(charge.amount_paise), charge.status, charge.created_on, charge.settled_on,
               receipt_no(charge.payment_id), charge.waive_reason]


@bp.get("/export/<kind>.csv")
@staff_only
def export(kind):
    builders = {"loans": _loans_rows, "books": _books_rows, "members": _members_rows, "charges": _charges_rows}
    if kind not in builders:
        raise ApiError("There's no such export.", 404)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    for row in builders[kind]():
        writer.writerow([csv_safe(value) for value in row])
    return Response("﻿" + buffer.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={kind}-{today()}.csv"})


# ── Audit log and reminders ───────────────────────────────────

@bp.get("/audit")
@admin_only
def audit_log():
    entries = db.session.scalars(select(AuditEntry).order_by(AuditEntry.id.desc()).limit(200))
    return jsonify(entries=[
        {"at": local_time(e.at), "by": e.actor.code if e.actor else "system", "action": e.action, "detail": e.detail}
        for e in entries])


@bp.post("/reminders")
@admin_only
def run_reminders():
    current_app.logger.info("Reminders started by %s", current_user().code)
    return jsonify(send_reminders())


@bp.get("/cron/daily")
def daily_job():
    """Called once a day by the host's scheduler, which sends the shared secret."""
    secret = current_app.config["CRON_SECRET"]
    sent = request.headers.get("Authorization", "")
    if not secret or not hmac.compare_digest(sent.encode(), f"Bearer {secret}".encode()):
        raise ApiError("Not allowed.", 401)
    return jsonify(send_reminders())
