"""Lending rules: issue, return, renew, holds and payments.

Functions here work inside the caller's transaction; the route commits.

Concurrency: before reading anything a decision depends on, we write to the member's
and/or the title's row (`lock`). Simultaneous requests for the same member or title then
wait their turn, on PostgreSQL and SQLite alike. Always lock the member before the book.
"""

from datetime import timedelta
from decimal import Decimal

from flask import current_app
from sqlalchemy import func, select, update

from ..models import ACTIVE_HOLDS, Book, Charge, Copy, Hold, Loan, Payment, User, audit, db
from ..utils import ApiError, rupees, to_paise, today

CONDITIONS = ("good", "damaged", "lost")
PAYMENT_METHODS = ("cash", "upi", "card", "other")
SHELF_STATUSES = ("available", "damaged", "lost", "withdrawn")
_NOT_ISSUABLE = {
    "on_loan": "That copy is already on loan.",
    "damaged": "That copy is marked damaged.",
    "lost": "That copy is marked lost. If it has turned up, mark it found first.",
    "withdrawn": "That copy has been withdrawn.",
}


def _setting(name):
    return current_app.config[name]


def _fresh(model, row_id):
    return db.session.get(model, row_id, populate_existing=True)


def lock(model, row_id):
    """Make other transactions touching this row wait, then return its current state."""
    db.session.execute(update(model).where(model.id == row_id).values(lock_version=model.lock_version + 1))
    return _fresh(model, row_id)


def get_or_404(model, row_id, label):
    row = _fresh(model, row_id)
    if row is None:
        raise ApiError(f"{label} not found.", 404)
    return row


# ── Charges ───────────────────────────────────────────────────

def late_days(loan, on=None) -> int:
    return max(0, ((on or today()) - loan.due_on).days)


def overdue_fine(loan, price_paise: int) -> int:
    """Daily fine, never more than the book is worth."""
    fine = late_days(loan) * to_paise(_setting("FINE_PER_DAY"))
    return min(fine, price_paise) if price_paise else fine


def charges_for(loan, condition: str, price_paise: int) -> list[tuple[str, int]]:
    """What returning this loan today, in this condition, would cost."""
    if condition == "lost":
        penalty = Decimal(price_paise) * Decimal(_setting("LOST_MULTIPLIER"))
        charges = [("lost", int(penalty))]
    else:
        charges = [("overdue", overdue_fine(loan, price_paise))]
        if condition == "damaged":
            charges.append(("damage", to_paise(_setting("DAMAGE_FEE"))))
    return [(kind, amount) for kind, amount in charges if amount > 0]


def unpaid_total(member_id: int) -> int:
    return db.session.scalar(
        select(func.coalesce(func.sum(Charge.amount_paise), 0))
        .where(Charge.member_id == member_id, Charge.status == "unpaid")
    )


def open_loans(member_id: int) -> list[Loan]:
    return db.session.scalars(
        select(Loan).where(Loan.member_id == member_id, Loan.returned_on.is_(None))
        .order_by(Loan.due_on, Loan.id)
    ).all()


def borrowing_blocks(member: User) -> list[str]:
    """Why this member may not borrow right now. Empty means they may."""
    blocks = []
    if not member.active:
        blocks.append("The account is disabled.")
    loans = open_loans(member.id)
    overdue = sum(1 for loan in loans if late_days(loan))
    if overdue:
        blocks.append(f"{overdue} overdue book(s) must be returned first.")
    owed = unpaid_total(member.id)
    if owed:
        blocks.append(f"₹{rupees(owed)} in unpaid charges.")
    if len(loans) >= _setting("MAX_LOANS"):
        blocks.append(f"Already at the limit of {_setting('MAX_LOANS')} books.")
    return blocks


def _has_on_loan(member_id: int, book_id: int) -> bool:
    return db.session.scalar(
        select(Loan.id).join(Copy, Loan.copy_id == Copy.id)
        .where(Loan.member_id == member_id, Loan.returned_on.is_(None), Copy.book_id == book_id)
        .limit(1)
    ) is not None


# ── Hold queue ────────────────────────────────────────────────

def _active_hold(member_id: int, book_id: int) -> Hold | None:
    return db.session.scalar(
        select(Hold).where(Hold.member_id == member_id, Hold.book_id == book_id,
                           Hold.status.in_(ACTIVE_HOLDS))
        .execution_options(populate_existing=True)
    )


def _next_waiting(book_id: int) -> Hold | None:
    return db.session.scalar(
        select(Hold).where(Hold.book_id == book_id, Hold.status == "waiting")
        .order_by(Hold.created_at, Hold.id).limit(1)
        .execution_options(populate_existing=True)
    )


def _release_copy(copy: Copy) -> None:
    """A good copy is free: keep it for the next person waiting, otherwise shelve it."""
    hold = _next_waiting(copy.book_id)
    if hold:
        hold.status = "ready"
        hold.copy_id = copy.id
        hold.ready_until = today() + timedelta(days=_setting("HOLD_DAYS"))
        copy.status = "held"
    else:
        copy.status = "available"
    db.session.flush()


def serve_queue(book_id: int) -> None:
    """Give copies sitting on the shelf to anyone waiting for this title."""
    shelf = db.session.scalars(
        select(Copy).where(Copy.book_id == book_id, Copy.status == "available")
        .order_by(Copy.barcode).execution_options(populate_existing=True)
    ).all()
    for copy in shelf:
        if _next_waiting(book_id) is None:
            break
        _release_copy(copy)


def expire_holds(book_id: int) -> int:
    """Pass on copies that weren't collected in time. Caller must hold the book lock."""
    stale = db.session.scalars(
        select(Hold).where(Hold.book_id == book_id, Hold.status == "ready", Hold.ready_until < today())
        .execution_options(populate_existing=True)
    ).all()
    for hold in stale:
        hold.status = "expired"
        db.session.flush()
        copy = _fresh(Copy, hold.copy_id)
        if copy.status == "held":
            _release_copy(copy)
    return len(stale)


# ── Issue, return, renew ──────────────────────────────────────

def issue(member_code: str, barcode: str, staff: User) -> Loan:
    member = db.session.scalar(select(User).where(User.code == member_code, User.role == "member"))
    if member is None:
        raise ApiError("No member with that ID.", 404)
    copy = db.session.scalar(select(Copy).where(Copy.barcode == barcode))
    if copy is None:
        raise ApiError("No copy with that barcode.", 404)

    member = lock(User, member.id)
    lock(Book, copy.book_id)
    expire_holds(copy.book_id)
    copy = _fresh(Copy, copy.id)

    blocks = borrowing_blocks(member)
    if blocks:
        raise ApiError(" ".join(blocks), 409)
    if _has_on_loan(member.id, copy.book_id):
        raise ApiError("This member already has a copy of this title.", 409)

    hold = _active_hold(member.id, copy.book_id)
    if copy.status == "held":
        if not (hold and hold.status == "ready" and hold.copy_id == copy.id):
            raise ApiError("That copy is being held for another member.", 409)
    elif copy.status != "available":
        raise ApiError(_NOT_ISSUABLE[copy.status], 409)

    claimed = db.session.execute(
        update(Copy).where(Copy.id == copy.id, Copy.status == copy.status).values(status="on_loan")
    )
    if claimed.rowcount != 1:
        raise ApiError("That copy was just issued to someone else.", 409)

    if hold:
        spare = hold.copy_id if hold.status == "ready" and hold.copy_id != copy.id else None
        hold.status = "fulfilled"
        db.session.flush()
        if spare:  # they took a different copy from the one set aside
            other = _fresh(Copy, spare)
            if other.status == "held":
                _release_copy(other)

    issued = today()
    loan = Loan(copy_id=copy.id, member_id=member.id, issued_on=issued,
                due_on=issued + timedelta(days=_setting("LOAN_DAYS")), issued_by=staff.id)
    db.session.add(loan)
    db.session.flush()
    audit("issue", f"{barcode} to {member.code}, due {loan.due_on}", staff)
    return loan


def return_loan(loan_id: int, condition: str, staff: User) -> tuple[Loan, list[Charge]]:
    if condition not in CONDITIONS:
        raise ApiError("Condition must be good, damaged or lost.")
    loan = get_or_404(Loan, loan_id, "Loan")
    lock(Book, _fresh(Copy, loan.copy_id).book_id)

    claimed = db.session.execute(
        update(Loan).where(Loan.id == loan_id, Loan.returned_on.is_(None))
        .values(returned_on=today(), outcome=condition, received_by=staff.id)
    )
    if claimed.rowcount != 1:
        raise ApiError("This book has already been returned.", 409)
    loan = _fresh(Loan, loan_id)
    copy = _fresh(Copy, loan.copy_id)

    charges = [
        Charge(loan_id=loan.id, member_id=loan.member_id, kind=kind, amount_paise=amount, created_on=today())
        for kind, amount in charges_for(loan, condition, copy.book.price_paise)
    ]
    db.session.add_all(charges)
    if condition == "good":
        _release_copy(copy)
    else:
        copy.status = condition  # stays off the shelf until staff mark it repaired or found
        db.session.flush()
        serve_queue(copy.book_id)
    total = sum(c.amount_paise for c in charges)
    audit("return", f"{copy.barcode} from {loan.member.code}: {condition}, charged ₹{rupees(total)}", staff)
    return loan, charges


def renew(loan_id: int, actor: User) -> Loan:
    loan = get_or_404(Loan, loan_id, "Loan")
    book_id = _fresh(Copy, loan.copy_id).book_id
    member = lock(User, loan.member_id)
    lock(Book, book_id)
    expire_holds(book_id)
    loan = _fresh(Loan, loan_id)

    if loan.returned_on:
        raise ApiError("That book has already been returned.", 409)
    if late_days(loan):
        raise ApiError("Overdue books can't be renewed.", 409)
    if loan.renewals >= _setting("MAX_RENEWALS"):
        raise ApiError(f"This loan has been renewed {loan.renewals} times, which is the limit.", 409)
    if _next_waiting(book_id):
        raise ApiError("Another member is waiting for this title.", 409)
    if not member.active or unpaid_total(member.id):
        raise ApiError("Unpaid charges or a disabled account block renewal.", 409)

    loan.due_on += timedelta(days=_setting("LOAN_DAYS"))
    loan.renewals += 1
    audit("renew", f"{loan.copy.barcode} for {member.code}, now due {loan.due_on}", actor)
    return loan


# ── Holds ─────────────────────────────────────────────────────

def place_hold(member_id: int, book_id: int, actor: User) -> Hold:
    member = lock(User, member_id)
    book = lock(Book, book_id)
    if member is None or member.role != "member":
        raise ApiError("Member not found.", 404)
    if book is None or book.archived:
        raise ApiError("Book not found.", 404)
    expire_holds(book_id)

    if not member.active or unpaid_total(member.id):
        raise ApiError("Unpaid charges or a disabled account block reservations.", 409)
    statuses = set(db.session.scalars(select(Copy.status).where(Copy.book_id == book_id)))
    if "available" in statuses:
        raise ApiError("A copy is on the shelf right now. Borrow it at the desk.", 409)
    if not statuses & {"on_loan", "held"}:
        raise ApiError("No copy of this title is in circulation.", 409)
    if _has_on_loan(member.id, book_id):
        raise ApiError("This title is already on loan to this account.", 409)
    if _active_hold(member.id, book_id):
        raise ApiError("This title is already reserved on this account.", 409)
    active = db.session.scalar(
        select(func.count(Hold.id)).where(Hold.member_id == member.id, Hold.status.in_(ACTIVE_HOLDS))
    )
    if active >= _setting("MAX_LOANS"):
        raise ApiError(f"A member can have at most {_setting('MAX_LOANS')} reservations.", 409)

    hold = Hold(book_id=book_id, member_id=member.id)
    db.session.add(hold)
    db.session.flush()
    audit("hold", f"{book.title} for {member.code}", actor)
    return hold


def cancel_hold(hold_id: int, actor: User) -> None:
    hold = get_or_404(Hold, hold_id, "Reservation")
    lock(Book, hold.book_id)
    hold = _fresh(Hold, hold_id)
    if hold.status not in ACTIVE_HOLDS:
        raise ApiError("That reservation is no longer active.", 409)
    set_aside = hold.copy_id if hold.status == "ready" else None
    hold.status = "cancelled"
    db.session.flush()
    if set_aside:
        copy = _fresh(Copy, set_aside)
        if copy.status == "held":
            _release_copy(copy)
    audit("cancel hold", f"{hold.book.title} for {hold.member.code}", actor)


def set_copy_status(copy_id: int, status: str, actor: User) -> Copy:
    """Mark a copy found, repaired, damaged, lost or withdrawn (not for copies on loan)."""
    if status not in SHELF_STATUSES:
        raise ApiError("Status must be available, damaged, lost or withdrawn.")
    copy = get_or_404(Copy, copy_id, "Copy")
    lock(Book, copy.book_id)
    copy = _fresh(Copy, copy_id)
    if copy.status == "on_loan":
        raise ApiError("This copy is on loan. Return it first.", 409)
    if copy.book.archived:
        raise ApiError("This title has been removed from the catalogue.", 409)
    if copy.status == "held":
        if status == "available":
            raise ApiError("This copy is already being held for a member.", 409)
        hold = db.session.scalar(select(Hold).where(Hold.copy_id == copy.id, Hold.status == "ready"))
        if hold:  # they go back to the front of the queue
            hold.status, hold.copy_id, hold.ready_until = "waiting", None, None
    if status == "available":
        _release_copy(copy)
    else:
        copy.status = status
        db.session.flush()
        serve_queue(copy.book_id)
    audit("copy status", f"{copy.barcode} marked {status}", actor)
    return copy


# ── Money ─────────────────────────────────────────────────────

def take_payment(member_id: int, charge_ids: list[int] | None, method: str, reference: str | None,
                 staff: User) -> Payment:
    """Record money received for some (or all) of a member's unpaid charges."""
    if method not in PAYMENT_METHODS:
        raise ApiError("Payment method must be cash, upi, card or other.")
    member = lock(User, member_id)
    if member is None:
        raise ApiError("Member not found.", 404)
    query = select(Charge).where(Charge.member_id == member_id, Charge.status == "unpaid")
    if charge_ids is not None:
        query = query.where(Charge.id.in_(charge_ids))
    charges = db.session.scalars(query.execution_options(populate_existing=True)).all()
    if not charges or (charge_ids is not None and len(charges) != len(set(charge_ids))):
        raise ApiError("Those charges are no longer all unpaid. Refresh and try again.", 409)

    payment = Payment(member_id=member_id, amount_paise=sum(c.amount_paise for c in charges),
                      method=method, reference=reference, received_by=staff.id)
    db.session.add(payment)
    db.session.flush()
    for charge in charges:
        charge.status, charge.payment_id, charge.settled_on = "paid", payment.id, today()
    audit("payment", f"₹{rupees(payment.amount_paise)} ({method}) from {member.code}", staff)
    return payment


def waive(charge_id: int, reason: str, admin: User) -> Charge:
    charge = get_or_404(Charge, charge_id, "Charge")
    lock(User, charge.member_id)
    charge = _fresh(Charge, charge_id)
    if charge.status != "unpaid":
        raise ApiError("Only unpaid charges can be waived.", 409)
    charge.status, charge.waived_by, charge.waive_reason, charge.settled_on = "waived", admin.id, reason, today()
    audit("waive", f"₹{rupees(charge.amount_paise)} for {charge.member.code}: {reason}", admin)
    return charge
