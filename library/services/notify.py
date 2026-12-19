"""Email reminders: due soon, overdue, and "your reserved book is ready"."""

import smtplib
import ssl
from email.message import EmailMessage

from flask import current_app
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from ..models import Book, Hold, Loan, ReminderLog, User, db
from ..utils import ApiError, today
from . import opening
from .circulation import due_date, expire_holds, late_days, lock

DUE_SOON_DAYS = 2


def expire_all_holds() -> int:
    stale = db.session.scalars(
        select(Hold.book_id).where(Hold.status == "ready", Hold.ready_until <= opening.overdue_cutoff(today()))
        .distinct()
    ).all()
    count = 0
    for book_id in stale:
        lock(Book, book_id)
        count += expire_holds(book_id)
        db.session.commit()
    return count


def _pending() -> list[tuple[str, str, str, str]]:
    """(key, address, subject, body) for every reminder not yet sent."""
    messages = []
    reachable = (User.email.is_not(None), User.active.is_(True))
    open_loans = db.session.scalars(
        select(Loan).join(User, Loan.member_id == User.id).where(Loan.returned_on.is_(None), *reachable)
    )
    for loan in open_loans:
        due = due_date(loan)  # a due date on a closed day means the next open day
        late = late_days(loan)
        title = loan.copy.book.title
        if late:
            key = f"overdue:{loan.id}:{(late - 1) // 7}"  # at most once a week
            subject = f"Overdue: {title}"
            line = f"'{title}' was due on {due:%d %B %Y}. A fine builds up for each day the library is open until it is returned."
        elif 0 <= (due - today()).days <= DUE_SOON_DAYS:
            key = f"due:{loan.id}:{due}"
            subject = f"Due {due:%d %b}: {title}"
            line = f"'{title}' is due back on {due:%d %B %Y}."
        else:
            continue
        messages.append((key, loan.member.email, subject, f"Hello {loan.member.name},\n\n{line}\n"))

    ready = db.session.scalars(
        select(Hold).join(User, Hold.member_id == User.id).where(Hold.status == "ready", *reachable)
    )
    for hold in ready:
        until = opening.next_open_day(hold.ready_until)
        body = (f"Hello {hold.member.name},\n\n'{hold.book.title}' is ready for you. "
                f"Please collect it by {until:%d %B %Y}.\n")
        messages.append((f"ready:{hold.id}:{until}", hold.member.email,
                         f"Ready to collect: {hold.book.title}", body))

    sent = set(db.session.scalars(select(ReminderLog.key).where(ReminderLog.key.in_([m[0] for m in messages]))))
    return [m for m in messages if m[0] not in sent]


def _connect():
    config = current_app.config
    context = ssl.create_default_context()
    if config["SMTP_PORT"] == 465:
        server = smtplib.SMTP_SSL(config["SMTP_HOST"], config["SMTP_PORT"], timeout=20, context=context)
    else:
        server = smtplib.SMTP(config["SMTP_HOST"], config["SMTP_PORT"], timeout=20)
        server.starttls(context=context)
    if config["SMTP_USER"]:
        server.login(config["SMTP_USER"], config["SMTP_PASSWORD"])
    return server


def send_reminders() -> dict:
    result = {"expired_holds": expire_all_holds(), "sent": 0, "failed": 0}
    pending = _pending()
    if not pending:
        return result
    config = current_app.config
    if not config["SMTP_HOST"]:
        return {**result, "pending": len(pending), "note": "Email is not set up (SMTP_HOST is empty)."}

    try:
        server = _connect()
    except (OSError, smtplib.SMTPException):
        current_app.logger.exception("Email server unreachable")
        raise ApiError("Couldn't connect to the email server. Check the SMTP settings.", 502) from None

    with server:
        for key, address, subject, body in pending:
            # claim it first, so two runs at the same moment can't both send it
            db.session.add(ReminderLog(key=key))
            try:
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                continue
            message = EmailMessage()
            message["From"] = config["SMTP_FROM"] or config["SMTP_USER"]
            message["To"] = address
            message["Subject"] = subject
            message.set_content(body)
            try:
                server.send_message(message)
                result["sent"] += 1
            except (OSError, smtplib.SMTPException):
                current_app.logger.exception("Could not send a reminder")
                db.session.execute(delete(ReminderLog).where(ReminderLog.key == key))
                db.session.commit()
                result["failed"] += 1
    return result
