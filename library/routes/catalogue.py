"""Books and copies."""

from flask import Blueprint, jsonify, request
from sqlalchemy import func, or_, select
from sqlalchemy.orm import selectinload

from ..auth import current_user, staff_only
from ..models import ACTIVE_HOLDS, Book, Copy, Hold, audit, db
from ..serializers import book_json
from ..services import isbn as open_library
from ..services.circulation import get_or_404, lock, serve_queue, set_copy_status
from ..services.importer import read_csv
from ..utils import ApiError, clean_code, clean_isbn, clean_text, json_body, to_paise, today

bp = Blueprint("catalogue", __name__, url_prefix="/api")

PER_PAGE = 24


def search_pattern(query: str) -> str:
    """A LIKE pattern that treats the user's text literally."""
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def search_args() -> tuple[str, int]:
    query = "".join(ch for ch in request.args.get("q", "") if ch >= " ").strip()[:100]
    page = max(1, min(request.args.get("page", 1, type=int), 10_000))
    return query, page


@bp.get("/books")
def list_books():
    user = current_user()
    staff = bool(user and user.is_staff and not user.must_change_password)
    text, page = search_args()

    query = select(Book).where(Book.archived.is_(False))
    if text:
        like = search_pattern(text)
        query = query.where(or_(
            *(column.ilike(like, escape="\\") for column in (Book.title, Book.author, Book.genre, Book.isbn)),
            Book.copies.any(Copy.barcode.ilike(like, escape="\\")),
        ))
    if request.args.get("available") == "1":
        query = query.where(Book.copies.any(Copy.status == "available"))

    total = db.session.scalar(select(func.count()).select_from(query.subquery()))
    books = db.session.scalars(
        query.options(selectinload(Book.copies))
        .order_by(func.lower(Book.title), Book.id)
        .limit(PER_PAGE).offset((page - 1) * PER_PAGE)
    ).all()
    return jsonify(books=[book_json(b, staff=staff) for b in books], total=total, page=page, per_page=PER_PAGE)


def _barcodes(value) -> list[str]:
    if isinstance(value, str):
        value = value.replace(",", " ").split()
    if not isinstance(value, list) or not value:
        raise ApiError("Enter at least one barcode.")
    if len(value) > 100:
        raise ApiError("Add at most 100 copies at a time.")
    codes = [clean_code(v, "Barcode") for v in value]
    if len(set(codes)) != len(codes):
        raise ApiError("The same barcode is listed twice.")
    taken = db.session.scalars(select(Copy.barcode).where(Copy.barcode.in_(codes))).all()
    if taken:
        raise ApiError(f"Barcode already used: {', '.join(sorted(taken))}", 409)
    return codes


def _book_fields(data: dict, *, partial=False) -> dict:
    checks = {
        "title": ("title", lambda v: clean_text(v, "Title", max_len=250)),
        "author": ("author", lambda v: clean_text(v, "Author", max_len=250)),
        "genre": ("genre", lambda v: clean_text(v, "Genre", max_len=80)),
        "price": ("price_paise", lambda v: to_paise(v, "Price")),
        "isbn": ("isbn", clean_isbn),
    }
    return {column: check(data.get(name)) for name, (column, check) in checks.items()
            if not partial or name in data}


def _live_book(book: Book | None) -> Book:
    if book is None or book.archived:
        raise ApiError("Book not found.", 404)
    return book


@bp.post("/books")
@staff_only
def add_book():
    data = json_body()
    fields, barcodes = _book_fields(data), _barcodes(data.get("barcodes"))
    book = None
    if fields["isbn"]:
        book = db.session.scalar(select(Book).where(Book.isbn == fields["isbn"]))
        if book and not book.archived:
            raise ApiError("A book with this ISBN is already listed. Add copies to it instead.", 409)
    if book:  # it was removed earlier; bring it back
        for name, value in fields.items():
            setattr(book, name, value)
        book.archived = False
    else:
        book = Book(**fields)
        db.session.add(book)
    db.session.add_all(Copy(book=book, barcode=code, added_on=today()) for code in barcodes)
    audit("add book", f"{book.title} ({', '.join(barcodes)})", current_user())
    db.session.commit()
    return jsonify(book=book_json(book, staff=True)), 201


@bp.patch("/books/<int:book_id>")
@staff_only
def edit_book(book_id):
    book = _live_book(get_or_404(Book, book_id, "Book"))
    fields = _book_fields(json_body(), partial=True)
    if fields.get("isbn") and db.session.scalar(
            select(Book.id).where(Book.isbn == fields["isbn"], Book.id != book_id)):
        raise ApiError("Another book already has that ISBN.", 409)
    for name, value in fields.items():
        setattr(book, name, value)
    audit("edit book", f"{book.title}: {', '.join(sorted(fields))}", current_user())
    db.session.commit()
    return jsonify(book=book_json(book, staff=True))


@bp.delete("/books/<int:book_id>")
@staff_only
def remove_book(book_id):
    """Hide a title from the catalogue. Its loan history is kept."""
    book = _live_book(lock(Book, book_id))
    reserved = db.session.scalar(
        select(Hold.id).where(Hold.book_id == book_id, Hold.status.in_(ACTIVE_HOLDS)).limit(1))
    if reserved or any(c.status in ("on_loan", "held") for c in book.copies):
        raise ApiError("This title is on loan or reserved. Return the copies and cancel reservations first.", 409)
    book.archived = True
    for copy in book.copies:
        copy.status = "withdrawn"
    audit("remove book", book.title, current_user())
    db.session.commit()
    return jsonify(ok=True)


@bp.post("/books/<int:book_id>/copies")
@staff_only
def add_copies(book_id):
    book = _live_book(lock(Book, book_id))
    barcodes = _barcodes(json_body().get("barcodes"))
    db.session.add_all(Copy(book=book, barcode=code, added_on=today()) for code in barcodes)
    db.session.flush()
    serve_queue(book_id)
    audit("add copies", f"{book.title} ({', '.join(barcodes)})", current_user())
    db.session.commit()
    db.session.refresh(book)
    return jsonify(book=book_json(book, staff=True)), 201


@bp.patch("/copies/<int:copy_id>")
@staff_only
def edit_copy(copy_id):
    copy = set_copy_status(copy_id, json_body().get("status"), current_user())
    db.session.commit()
    return jsonify(copy={"id": copy.id, "barcode": copy.barcode, "status": copy.status})


@bp.get("/isbn/<isbn>")
@staff_only
def isbn_lookup(isbn):
    cleaned = clean_isbn(isbn)
    if not cleaned:
        raise ApiError("Enter an ISBN.")
    return jsonify(open_library.lookup(cleaned))


@bp.post("/books/import")
@staff_only
def import_books():
    """One CSV row per physical copy; rows for the same title share one catalogue entry."""
    rows = read_csv(json_body().get("csv"), ("barcode", "title", "author", "genre", "price"), max_rows=1000)
    added, skipped, seen, books = 0, [], set(), {}
    for line, row in enumerate(rows, start=2):
        try:
            barcode = clean_code(row.get("barcode"), "Barcode")
            if barcode in seen or db.session.scalar(select(Copy.id).where(Copy.barcode == barcode)):
                raise ApiError(f"Barcode {barcode} is already used.")
            fields = _book_fields(row)
        except ApiError as error:
            skipped.append({"line": line, "reason": error.message})
            continue
        key = fields["isbn"] or (fields["title"].lower(), fields["author"].lower())
        if key not in books:
            same = (Book.isbn == fields["isbn"]) if fields["isbn"] else (
                (func.lower(Book.title) == fields["title"].lower())
                & (func.lower(Book.author) == fields["author"].lower()) & Book.archived.is_(False))
            books[key] = db.session.scalar(select(Book).where(same).limit(1)) or Book(**fields)
            books[key].archived = False
            db.session.add(books[key])
        db.session.add(Copy(book=books[key], barcode=barcode, added_on=today()))
        seen.add(barcode)
        added += 1
    db.session.flush()
    for book in books.values():
        serve_queue(book.id)
    audit("import books", f"{added} copies added, {len(skipped)} rows skipped", current_user())
    db.session.commit()
    return jsonify(added=added, skipped=skipped)
