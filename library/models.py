"""Database tables."""

from datetime import date, datetime

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import ForeignKey, Index, MetaData, String, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from .utils import utcnow

# Every constraint gets a predictable name, so a later migration can change or drop it.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


db = SQLAlchemy(model_class=Base)

STAFF_ROLES = ("admin", "librarian")
ACTIVE_HOLDS = ("waiting", "ready")


@event.listens_for(Engine, "connect")
def _sqlite_pragmas(dbapi_connection, _record):
    if type(dbapi_connection).__module__.startswith("sqlite3"):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()


def _partial_unique(name, *columns, where):
    """A uniqueness rule that applies only to some rows (PostgreSQL and SQLite)."""
    return Index(name, *columns, unique=True, sqlite_where=text(where), postgresql_where=text(where))


class User(db.Model):
    """Members and staff. `code` is the member ID / roll number or staff username."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str | None] = mapped_column(String(254))
    role: Mapped[str] = mapped_column(String(10), default="member")
    password_hash: Mapped[str] = mapped_column(String(255))
    active: Mapped[bool] = mapped_column(default=True)
    must_change_password: Mapped[bool] = mapped_column(default=True)
    failed_logins: Mapped[int] = mapped_column(default=0)
    locked_until: Mapped[datetime | None]
    session_version: Mapped[int] = mapped_column(default=0)  # bumping it signs the user out
    lock_version: Mapped[int] = mapped_column(default=0)     # see services/circulation.py
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    @property
    def is_staff(self) -> bool:
        return self.role in STAFF_ROLES


class Book(db.Model):
    """A title. The physical books on the shelf are its copies."""

    __tablename__ = "books"

    id: Mapped[int] = mapped_column(primary_key=True)
    isbn: Mapped[str | None] = mapped_column(String(13), unique=True)
    title: Mapped[str] = mapped_column(String(250))
    author: Mapped[str] = mapped_column(String(250))
    genre: Mapped[str] = mapped_column(String(80))
    price_paise: Mapped[int]
    archived: Mapped[bool] = mapped_column(default=False)
    lock_version: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    copies: Mapped[list["Copy"]] = relationship(back_populates="book", order_by="Copy.barcode")


class Copy(db.Model):
    __tablename__ = "copies"

    id: Mapped[int] = mapped_column(primary_key=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("books.id"), index=True)
    barcode: Mapped[str] = mapped_column(String(32), unique=True)
    # available | on_loan | held | damaged | lost | withdrawn
    status: Mapped[str] = mapped_column(String(10), default="available")
    added_on: Mapped[date]

    book: Mapped[Book] = relationship(back_populates="copies")


class Loan(db.Model):
    __tablename__ = "loans"
    __table_args__ = (
        _partial_unique("uq_open_loan_per_copy", "copy_id", where="returned_on IS NULL"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    copy_id: Mapped[int] = mapped_column(ForeignKey("copies.id"), index=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    issued_on: Mapped[date]
    due_on: Mapped[date]
    returned_on: Mapped[date | None]
    returned_at: Mapped[datetime | None]  # the exact moment (UTC): undoing a return is allowed for a while after it
    outcome: Mapped[str | None] = mapped_column(String(10))  # good | damaged | lost
    renewals: Mapped[int] = mapped_column(default=0)
    issued_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    received_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))

    copy: Mapped[Copy] = relationship()
    member: Mapped[User] = relationship(foreign_keys=[member_id])


class Hold(db.Model):
    """A reservation for the next copy of a title that comes back."""

    __tablename__ = "holds"
    __table_args__ = (
        _partial_unique("uq_active_hold", "book_id", "member_id", where="status IN ('waiting', 'ready')"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("books.id"), index=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    status: Mapped[str] = mapped_column(String(10), default="waiting")  # + ready | fulfilled | cancelled | expired
    copy_id: Mapped[int | None] = mapped_column(ForeignKey("copies.id"))
    ready_until: Mapped[date | None]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    book: Mapped[Book] = relationship()
    member: Mapped[User] = relationship()
    copy: Mapped[Copy | None] = relationship()


class Payment(db.Model):
    """Money received; its id is the receipt number."""

    __tablename__ = "payments"

    id: Mapped[int] = mapped_column(primary_key=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    amount_paise: Mapped[int]
    method: Mapped[str] = mapped_column(String(10))  # cash | upi | card | other
    reference: Mapped[str | None] = mapped_column(String(80))
    received_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    # A receipt entered by mistake is voided, never deleted: the record stays, the money doesn't count.
    voided_at: Mapped[datetime | None]
    voided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    void_reason: Mapped[str | None] = mapped_column(String(200))

    member: Mapped[User] = relationship(foreign_keys=[member_id])


class Charge(db.Model):
    """A fine or penalty owed for a loan."""

    __tablename__ = "charges"

    id: Mapped[int] = mapped_column(primary_key=True)
    loan_id: Mapped[int] = mapped_column(ForeignKey("loans.id"), index=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(10))  # overdue | damage | lost
    amount_paise: Mapped[int]
    status: Mapped[str] = mapped_column(String(8), default="unpaid")  # unpaid | paid | waived | void
    created_on: Mapped[date]
    settled_on: Mapped[date | None]
    payment_id: Mapped[int | None] = mapped_column(ForeignKey("payments.id"))
    waived_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    waive_reason: Mapped[str | None] = mapped_column(String(200))

    loan: Mapped[Loan] = relationship()
    member: Mapped[User] = relationship(foreign_keys=[member_id])


class ClosedDay(db.Model):
    """A date the library is shut (a holiday). Nothing falls due on it and no fine builds up."""

    __tablename__ = "closed_days"

    id: Mapped[int] = mapped_column(primary_key=True)
    day: Mapped[date] = mapped_column(unique=True)
    reason: Mapped[str] = mapped_column(String(100))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class AuditEntry(db.Model):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(40))
    detail: Mapped[str] = mapped_column(String(300), default="")

    actor: Mapped[User | None] = relationship()


class ReminderLog(db.Model):
    """One row per reminder email sent, so nobody is emailed twice."""

    __tablename__ = "reminder_log"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    sent_at: Mapped[datetime] = mapped_column(default=utcnow)


def audit(action: str, detail: str, actor: User | None) -> None:
    db.session.add(AuditEntry(action=action, detail=detail[:300], actor_id=actor.id if actor else None))
