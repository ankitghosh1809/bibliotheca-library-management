"""Member records and staff accounts."""

from flask import Blueprint, jsonify
from sqlalchemy import func, or_, select
from werkzeug.security import generate_password_hash

from ..auth import admin_only, current_user, signed_in, staff_only, temporary_password
from ..models import ACTIVE_HOLDS, STAFF_ROLES, Charge, Hold, Loan, Payment, User, audit, db
from ..serializers import charge_json, hold_json, loan_json, member_json, payment_json
from ..services.circulation import borrowing_blocks, get_or_404, open_loans, undoable_returns, unpaid_total
from ..services.importer import read_csv
from ..utils import ApiError, clean_code, clean_email, clean_text, json_body, rupees
from .catalogue import PER_PAGE, search_args, search_pattern

bp = Blueprint("members", __name__, url_prefix="/api")


def account(member: User, staff: User | None = None) -> dict:
    """Everything about one member: loans, reservations, charges and receipts.
    Staff also learn which past returns they could still undo."""
    history = db.session.scalars(
        select(Loan).where(Loan.member_id == member.id, Loan.returned_on.is_not(None))
        .order_by(Loan.returned_on.desc(), Loan.id.desc()).limit(50)).all()
    undoable = undoable_returns(history, staff) if staff else set()
    holds = db.session.scalars(
        select(Hold).where(Hold.member_id == member.id, Hold.status.in_(ACTIVE_HOLDS)).order_by(Hold.id))
    unpaid = db.session.scalars(
        select(Charge).where(Charge.member_id == member.id, Charge.status == "unpaid").order_by(Charge.id)).all()
    settled = db.session.scalars(
        select(Charge).where(Charge.member_id == member.id, Charge.status != "unpaid")
        .order_by(Charge.id.desc()).limit(50)).all()
    payments = db.session.scalars(
        select(Payment).where(Payment.member_id == member.id).order_by(Payment.id.desc()).limit(50))
    return {
        "member": member_json(member),
        "blocks": borrowing_blocks(member),
        "unpaid": rupees(unpaid_total(member.id)),
        "loans": [loan_json(loan) for loan in open_loans(member.id)],
        "history": [{**loan_json(loan), **({"can_undo": loan.id in undoable} if staff else {})} for loan in history],
        "holds": [hold_json(hold) for hold in holds],
        "charges": [charge_json(c) for c in [*unpaid, *settled]],
        "payments": [payment_json(p) for p in payments],
    }


@bp.get("/me")
@signed_in
def my_account():
    user = current_user()
    return jsonify(account(user) if user.role == "member" else {"member": member_json(user)})


def _new_user(code: str, name: str, email: str | None, role: str) -> tuple[User, str]:
    if db.session.scalar(select(User.id).where(User.code == code)):
        raise ApiError(f"The ID {code} is already taken.", 409)
    password = temporary_password()
    user = User(code=code, name=name, email=email, role=role, password_hash=generate_password_hash(password))
    db.session.add(user)
    db.session.flush()
    audit(f"new {role}", code, current_user())
    return user, password


def _reset_password(user: User) -> str:
    password = temporary_password()
    user.password_hash = generate_password_hash(password)
    user.must_change_password = True
    user.session_version += 1
    user.failed_logins, user.locked_until = 0, None
    audit("password reset", user.code, current_user())
    return password


def _member(member_id: int) -> User:
    member = get_or_404(User, member_id, "Member")
    if member.role != "member":
        raise ApiError("Member not found.", 404)
    return member


@bp.get("/members")
@staff_only
def list_members():
    text, page = search_args()
    query = select(User).where(User.role == "member")
    if text:
        like = search_pattern(text)
        query = query.where(or_(*(c.ilike(like, escape="\\") for c in (User.code, User.name, User.email))))
    total = db.session.scalar(select(func.count()).select_from(query.subquery()))
    members = db.session.scalars(
        query.order_by(func.lower(User.name), User.id).limit(PER_PAGE).offset((page - 1) * PER_PAGE)).all()
    ids = [m.id for m in members]
    loans = dict(db.session.execute(
        select(Loan.member_id, func.count()).where(Loan.returned_on.is_(None), Loan.member_id.in_(ids))
        .group_by(Loan.member_id)).all())
    owed = dict(db.session.execute(
        select(Charge.member_id, func.sum(Charge.amount_paise))
        .where(Charge.status == "unpaid", Charge.member_id.in_(ids)).group_by(Charge.member_id)).all())
    return jsonify(
        members=[{**member_json(m), "on_loan": loans.get(m.id, 0), "unpaid": rupees(owed.get(m.id, 0))}
                 for m in members],
        total=total, page=page, per_page=PER_PAGE)


@bp.post("/members")
@staff_only
def add_member():
    data = json_body()
    user, password = _new_user(clean_code(data.get("member_id"), "Member ID"),
                               clean_text(data.get("name"), "Name"), clean_email(data.get("email")), "member")
    db.session.commit()
    return jsonify(member=member_json(user), temporary_password=password), 201


@bp.post("/members/import")
@staff_only
def import_members():
    # hashing each password takes a moment, so keep batches modest
    rows = read_csv(json_body().get("csv"), ("member_id", "name"), max_rows=200)
    created, skipped = [], []
    for line, row in enumerate(rows, start=2):
        try:
            user, password = _new_user(clean_code(row.get("member_id"), "Member ID"),
                                       clean_text(row.get("name"), "Name"),
                                       clean_email(row.get("email")), "member")
        except ApiError as error:
            skipped.append({"line": line, "reason": error.message})
            continue
        created.append({"member_id": user.code, "name": user.name, "temporary_password": password})
    db.session.commit()
    return jsonify(created=created, skipped=skipped)


@bp.get("/members/<int:member_id>")
@staff_only
def get_member(member_id):
    return jsonify(account(_member(member_id), staff=current_user()))


@bp.patch("/members/<int:member_id>")
@staff_only
def edit_member(member_id):
    member = _member(member_id)
    data = json_body()
    if "name" in data:
        member.name = clean_text(data["name"], "Name")
    if "email" in data:
        member.email = clean_email(data["email"])
    if "active" in data:
        if not isinstance(data["active"], bool):
            raise ApiError("active must be true or false.")
        member.active = data["active"]
        member.session_version += 1
    audit("edit member", f"{member.code}: {', '.join(sorted(data))}", current_user())
    db.session.commit()
    return jsonify(member=member_json(member))


@bp.post("/members/<int:member_id>/password")
@staff_only
def reset_member_password(member_id):
    password = _reset_password(_member(member_id))
    db.session.commit()
    return jsonify(temporary_password=password)


# ── Staff accounts (admin only) ───────────────────────────────

def _other_staff(user_id: int) -> User:
    user = get_or_404(User, user_id, "Account")
    if not user.is_staff:
        raise ApiError("Account not found.", 404)
    if user.id == current_user().id:
        raise ApiError("You can't do this to your own account.", 409)
    return user


@bp.get("/staff")
@admin_only
def list_staff():
    staff = db.session.scalars(select(User).where(User.role.in_(STAFF_ROLES)).order_by(User.code))
    return jsonify(staff=[member_json(u) for u in staff])


@bp.post("/staff")
@admin_only
def add_staff():
    data = json_body()
    if data.get("role") not in STAFF_ROLES:
        raise ApiError("Role must be librarian or admin.")
    user, password = _new_user(clean_code(data.get("username"), "Username"),
                               clean_text(data.get("name"), "Name"), clean_email(data.get("email")), data["role"])
    db.session.commit()
    return jsonify(member=member_json(user), temporary_password=password), 201


@bp.patch("/staff/<int:user_id>")
@admin_only
def edit_staff(user_id):
    user = _other_staff(user_id)
    active = json_body().get("active")
    if not isinstance(active, bool):
        raise ApiError("active must be true or false.")
    user.active = active
    user.session_version += 1
    audit("staff " + ("enabled" if active else "disabled"), user.code, current_user())
    db.session.commit()
    return jsonify(member=member_json(user))


@bp.post("/staff/<int:user_id>/password")
@admin_only
def reset_staff_password(user_id):
    password = _reset_password(_other_staff(user_id))
    db.session.commit()
    return jsonify(temporary_password=password)
