"""Reading CSV files, and importing data from the old JSON-file version."""

import csv
import io
import itertools
import json
from datetime import date

from sqlalchemy import func, select
from werkzeug.security import generate_password_hash

from ..auth import temporary_password
from ..models import Book, Charge, Copy, Loan, User, db
from ..utils import ApiError, clean_code, clean_text, to_paise, today


def read_csv(text, required: tuple[str, ...], *, max_rows: int) -> list[dict]:
    if not isinstance(text, str) or not text.strip():
        raise ApiError("Choose a CSV file.")
    try:
        reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))  # Excel adds a byte-order mark
        headers = [(h or "").strip().lower() for h in reader.fieldnames or []]
        missing = [c for c in required if c not in headers]
        if missing:
            raise ApiError(f"The CSV is missing these columns: {', '.join(missing)}.")
        reader.fieldnames = headers
        rows = list(itertools.islice(reader, max_rows + 1))
    except csv.Error:
        raise ApiError("That file isn't a readable CSV.") from None
    if len(rows) > max_rows:
        raise ApiError(f"Import at most {max_rows} rows at a time.")
    return [{k: (v or "").strip() for k, v in row.items() if k} for row in rows]


def import_legacy(books_path, transactions_path=None) -> dict:
    """Move data/books.json (and optionally transactions.json) into an empty database."""
    if db.session.scalar(select(func.count(Book.id))):
        raise ApiError("The catalogue already has books; the old data is only imported into an empty one.")

    with open(books_path, encoding="utf-8") as handle:
        old_books = json.load(handle)
    titles, copies = {}, {}
    for row in old_books:
        key = (row["title"].strip().lower(), row["author"].strip().lower())
        if key not in titles:
            titles[key] = Book(title=clean_text(row["title"], "Title", max_len=250),
                               author=clean_text(row["author"], "Author", max_len=250),
                               genre=clean_text(row["genre"], "Genre", max_len=80),
                               price_paise=to_paise(row["price"], "Price"))
            db.session.add(titles[key])
        barcode = clean_code(row["book_id"], "Book ID")
        added = date.fromisoformat(row["added_on"]) if row.get("added_on") else today()
        copies[barcode] = Copy(book=titles[key], barcode=barcode, added_on=added)
        db.session.add(copies[barcode])
    db.session.flush()

    loans, skipped, members = 0, [], {}
    old_loans = []
    if transactions_path:
        with open(transactions_path, encoding="utf-8") as handle:
            old_loans = json.load(handle)
    for row in sorted(old_loans, key=lambda r: (r["borrow_date"], r["txn_id"])):
        try:
            code = clean_code(row["borrower_id"], "Borrower ID")
            copy = copies[row["book_id"].strip().upper()]
        except (ApiError, KeyError):
            skipped.append(row.get("txn_id"))
            continue
        member = members.get(code) or db.session.scalar(select(User).where(User.code == code))
        if member is None:
            member = User(code=code, name=clean_text(row["borrower_name"], "Name"), role="member",
                          password_hash=generate_password_hash(temporary_password()))
            db.session.add(member)
            db.session.flush()
        members[code] = member

        is_open = row["status"] == "borrowed"
        if is_open and copy.status == "on_loan":
            skipped.append(row.get("txn_id"))
            continue
        outcome = None if is_open else {"returned": "good"}.get(row["status"], row["status"])
        loan = Loan(copy_id=copy.id, member_id=member.id, issued_on=date.fromisoformat(row["borrow_date"]),
                    due_on=date.fromisoformat(row["due_date"]), outcome=outcome,
                    returned_on=None if is_open else date.fromisoformat(row["return_date"]))
        db.session.add(loan)
        db.session.flush()
        loans += 1
        copy.status = "on_loan" if is_open else ("available" if outcome == "good" else outcome)
        # The old app counted every charge as collected, so they come in as paid.
        for kind, amount in (("overdue", row.get("fine")),
                             ("lost" if outcome == "lost" else "damage", row.get("penalty"))):
            if amount:
                db.session.add(Charge(loan_id=loan.id, member_id=member.id, kind=kind, status="paid",
                                      amount_paise=to_paise(amount), created_on=loan.returned_on or today(),
                                      settled_on=loan.returned_on or today()))
    db.session.flush()
    return {"titles": len(titles), "copies": len(copies), "loans": loans, "members": len(members), "skipped": skipped}
