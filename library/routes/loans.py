"""The circulation desk: issue, return, renew, reservations and payments."""

from flask import Blueprint, jsonify, request
from sqlalchemy import func, select

from ..auth import admin_only, current_user, signed_in, staff_only
from ..models import ACTIVE_HOLDS, Copy, Hold, Loan, User, db
from ..serializers import charge_json, hold_json, loan_json, member_json, payment_json
from ..services import circulation, opening
from ..utils import ApiError, clean_code, clean_date, clean_id, clean_text, json_body, rupees, today
from .catalogue import PER_PAGE, search_args

bp = Blueprint("loans", __name__, url_prefix="/api")


def _member_by_code(code: str) -> User:
    member = db.session.scalar(select(User).where(User.code == code, User.role == "member"))
    if member is None:
        raise ApiError("No member with that ID.", 404)
    return member


@bp.get("/desk/member/<code>")
@staff_only
def desk_member(code):
    """A quick check before issuing: who is this, and may they borrow?"""
    member = _member_by_code(clean_code(code, "Member ID"))
    holds = db.session.scalars(select(Hold).where(Hold.member_id == member.id, Hold.status.in_(ACTIVE_HOLDS)))
    return jsonify(member=member_json(member), blocks=circulation.borrowing_blocks(member),
                   loans=[loan_json(loan) for loan in circulation.open_loans(member.id)],
                   holds=[hold_json(h) for h in holds])


@bp.post("/issue")
@staff_only
def issue_book():
    data = json_body()
    loan = circulation.issue(clean_code(data.get("member_id"), "Member ID"),
                             clean_code(data.get("barcode"), "Barcode"), current_user())
    db.session.commit()
    return jsonify(loan=loan_json(loan, with_member=True)), 201


def _quote(loan: Loan) -> dict:
    """The charges for each way the book could come back, shown before confirming."""
    price = loan.copy.book.price_paise
    quote = {}
    for condition in circulation.CONDITIONS:
        items = circulation.charges_for(loan, condition, price)
        quote[condition] = {"total": rupees(sum(amount for _, amount in items)),
                            "items": [{"kind": kind, "amount": rupees(amount)} for kind, amount in items]}
    return quote


@bp.get("/loans/lookup")
@staff_only
def lookup_loan():
    """Find the open loan for a scanned barcode."""
    barcode = clean_code(request.args.get("barcode"), "Barcode")
    loan = db.session.scalar(
        select(Loan).join(Copy, Loan.copy_id == Copy.id)
        .where(Copy.barcode == barcode, Loan.returned_on.is_(None)))
    if loan is None:
        exists = db.session.scalar(select(Copy.id).where(Copy.barcode == barcode))
        raise ApiError("That copy is not on loan." if exists else "No copy with that barcode.", 404)
    return jsonify(loan=loan_json(loan, with_member=True), quote=_quote(loan))


@bp.get("/loans/<int:loan_id>/quote")
@staff_only
def quote_loan(loan_id):
    loan = circulation.get_or_404(Loan, loan_id, "Loan")
    if loan.returned_on:
        raise ApiError("This book has already been returned.", 409)
    return jsonify(loan=loan_json(loan, with_member=True), quote=_quote(loan))


@bp.post("/loans/<int:loan_id>/return")
@staff_only
def return_book(loan_id):
    loan, charges = circulation.return_loan(loan_id, json_body().get("condition"), current_user())
    db.session.commit()
    held = db.session.scalar(select(Hold).where(Hold.copy_id == loan.copy_id, Hold.status == "ready"))
    return jsonify(
        loan=loan_json(loan, with_member=True),
        charges=[charge_json(c) for c in charges],
        total=rupees(sum(c.amount_paise for c in charges)),
        held_for=hold_json(held, with_member=True) if held else None)


@bp.post("/loans/<int:loan_id>/undo-return")
@staff_only
def undo_return(loan_id):
    loan = circulation.undo_return(loan_id, current_user())
    db.session.commit()
    return jsonify(loan=loan_json(loan, with_member=True))


@bp.patch("/loans/<int:loan_id>/due")
@staff_only
def change_due_date(loan_id):
    data = json_body()
    new_due = clean_date(data.get("due_on"), "Due date")
    reason = clean_text(data.get("reason"), "Reason", max_len=120)
    loan, moved = circulation.change_due_date(loan_id, new_due, reason, current_user())
    db.session.commit()
    return jsonify(loan=loan_json(loan, with_member=True), moved_to_open_day=moved)


def _own_or_staff(model, row_id, label):
    """Members may only touch their own records; others look as if they don't exist."""
    user = current_user()
    row = db.session.get(model, row_id)
    if row is None or (not user.is_staff and row.member_id != user.id):
        raise ApiError(f"{label} not found.", 404)
    return row


@bp.post("/loans/<int:loan_id>/renew")
@signed_in
def renew_loan(loan_id):
    _own_or_staff(Loan, loan_id, "Loan")
    loan = circulation.renew(loan_id, current_user())
    db.session.commit()
    return jsonify(loan=loan_json(loan))


@bp.get("/loans")
@staff_only
def list_loans():
    _, page = search_args()
    status = request.args.get("status", "all")
    filters = {
        "all": (),
        "open": (Loan.returned_on.is_(None),),
        "overdue": (Loan.returned_on.is_(None), Loan.due_on <= opening.overdue_cutoff(today())),
        "returned": (Loan.outcome == "good",),
        "damaged": (Loan.outcome == "damaged",),
        "lost": (Loan.outcome == "lost",),
    }
    if status not in filters:
        raise ApiError("Unknown filter.")
    query = select(Loan).where(*filters[status])
    total = db.session.scalar(select(func.count()).select_from(query.subquery()))
    loans = db.session.scalars(query.order_by(Loan.id.desc()).limit(PER_PAGE).offset((page - 1) * PER_PAGE))
    return jsonify(loans=[loan_json(loan, with_member=True) for loan in loans],
                   total=total, page=page, per_page=PER_PAGE)


@bp.post("/holds")
@signed_in
def add_hold():
    data, user = json_body(), current_user()
    member_id = _member_by_code(clean_code(data.get("member_id"), "Member ID")).id if user.is_staff else user.id
    hold = circulation.place_hold(member_id, clean_id(data.get("book_id"), "Book"), user)
    db.session.commit()
    return jsonify(hold=hold_json(hold)), 201


@bp.delete("/holds/<int:hold_id>")
@signed_in
def remove_hold(hold_id):
    _own_or_staff(Hold, hold_id, "Reservation")
    circulation.cancel_hold(hold_id, current_user())
    db.session.commit()
    return jsonify(ok=True)


@bp.post("/members/<int:member_id>/payments")
@staff_only
def take_payment(member_id):
    data = json_body()
    ids = data.get("charge_ids")
    if ids is not None:
        if not isinstance(ids, list) or not 0 < len(ids) <= 500:
            raise ApiError("charge_ids must be a list.")
        ids = [clean_id(i, "Charge") for i in ids]
    reference = clean_text(data.get("reference"), "Reference", max_len=80, required=False)
    payment = circulation.take_payment(member_id, ids, data.get("method"), reference, current_user())
    db.session.commit()
    return jsonify(payment=payment_json(payment)), 201


@bp.post("/payments/<int:payment_id>/void")
@admin_only
def void_payment(payment_id):
    reason = clean_text(json_body().get("reason"), "Reason", max_len=150)
    payment = circulation.void_payment(payment_id, reason, current_user())
    db.session.commit()
    return jsonify(payment=payment_json(payment))


@bp.post("/charges/<int:charge_id>/waive")
@admin_only
def waive_charge(charge_id):
    reason = clean_text(json_body().get("reason"), "Reason", max_len=200)
    charge = circulation.waive(charge_id, reason, current_user())
    db.session.commit()
    return jsonify(charge=charge_json(charge))
