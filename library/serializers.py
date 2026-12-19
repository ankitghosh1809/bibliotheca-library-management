"""Turn database rows into the JSON the web page reads."""

from datetime import timezone
from zoneinfo import ZoneInfo

from flask import current_app

from .services import opening
from .services.circulation import due_date, late_days, overdue_fine
from .utils import receipt_no, rupees


def _day(value):
    return value.isoformat() if value else None


def local_time(value) -> str:
    """A stored UTC time, shown in the library's timezone."""
    zone = ZoneInfo(current_app.config["TIMEZONE"])
    return value.replace(tzinfo=timezone.utc).astimezone(zone).strftime("%Y-%m-%d %H:%M")


def book_json(book, *, staff: bool) -> dict:
    stock = [c for c in book.copies if c.status != "withdrawn"]
    data = {
        "id": book.id, "title": book.title, "author": book.author, "genre": book.genre,
        "isbn": book.isbn, "price": rupees(book.price_paise),
        "total_copies": len(stock),
        "available_copies": sum(1 for c in stock if c.status == "available"),
        # nothing on the shelf, but a copy will come back: the same rule place_hold applies
        "reservable": (not any(c.status == "available" for c in stock)
                       and any(c.status in ("on_loan", "held") for c in stock)),
    }
    if staff:
        data["copies"] = [{"id": c.id, "barcode": c.barcode, "status": c.status} for c in book.copies]
    return data


def member_json(user) -> dict:
    return {"id": user.id, "member_id": user.code, "name": user.name, "email": user.email,
            "role": user.role, "active": user.active}


def loan_json(loan, *, with_member=False) -> dict:
    is_open = loan.returned_on is None
    book = loan.copy.book
    data = {
        "id": loan.id, "txn_id": f"TXN-{loan.id:06d}",
        "barcode": loan.copy.barcode, "book_id": book.id, "title": book.title,
        "issued_on": _day(loan.issued_on), "due_on": _day(due_date(loan) if is_open else loan.due_on),
        "returned_on": _day(loan.returned_on),
        "outcome": loan.outcome, "renewals": loan.renewals,
        "overdue_days": late_days(loan) if is_open else 0,
        "fine_so_far": rupees(overdue_fine(loan, book.price_paise)) if is_open else 0,
    }
    if with_member:
        data["member"] = {"id": loan.member.id, "member_id": loan.member.code, "name": loan.member.name}
    return data


def hold_json(hold, *, with_member=False) -> dict:
    ready = hold.status == "ready"
    data = {
        "id": hold.id, "book_id": hold.book_id, "title": hold.book.title, "status": hold.status,
        "barcode": hold.copy.barcode if ready and hold.copy else None,
        "ready_until": _day(opening.next_open_day(hold.ready_until)) if ready else None,
    }
    if with_member:
        data["member"] = {"id": hold.member.id, "member_id": hold.member.code, "name": hold.member.name}
    return data


def charge_json(charge) -> dict:
    return {
        "id": charge.id, "kind": charge.kind, "amount": rupees(charge.amount_paise), "status": charge.status,
        "created_on": _day(charge.created_on), "settled_on": _day(charge.settled_on),
        "title": charge.loan.copy.book.title, "barcode": charge.loan.copy.barcode,
        "receipt_no": receipt_no(charge.payment_id), "waive_reason": charge.waive_reason,
    }


def payment_json(payment) -> dict:
    return {
        "id": payment.id, "receipt_no": receipt_no(payment.id), "amount": rupees(payment.amount_paise),
        "method": payment.method, "reference": payment.reference, "at": local_time(payment.created_at),
        "voided": payment.voided_at is not None, "void_reason": payment.void_reason,
        "voided_at": local_time(payment.voided_at) if payment.voided_at else None,
    }
