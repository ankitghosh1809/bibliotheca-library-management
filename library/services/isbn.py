"""Fill in book details from an ISBN using Open Library (free, no API key)."""

import json
from urllib.request import Request, urlopen

from ..utils import ApiError

_URL = "https://openlibrary.org/api/books?format=json&jscmd=data&bibkeys=ISBN:{}"
_AGENT = "Bibliotheca-Library/2.0 (https://github.com/ankitghosh1809/bibliotheca-library-management)"


def lookup(isbn: str) -> dict:
    """`isbn` must already be validated (digits only)."""
    try:
        with urlopen(Request(_URL.format(isbn), headers={"User-Agent": _AGENT}), timeout=8) as response:
            data = json.load(response)
    except (OSError, ValueError):
        raise ApiError("Couldn't reach Open Library. Type the details in instead.", 502) from None
    record = data.get(f"ISBN:{isbn}") if isinstance(data, dict) else None
    if not record:
        raise ApiError("Open Library doesn't know that ISBN. Type the details in instead.", 404)

    title = record.get("title") or ""
    if record.get("subtitle"):
        title = f"{title}: {record['subtitle']}"
    authors = ", ".join(a["name"] for a in record.get("authors", []) if a.get("name"))
    subjects = [s["name"] for s in record.get("subjects", []) if s.get("name")]
    return {"isbn": isbn, "title": title[:250], "author": authors[:250],
            "genre": (subjects[0] if subjects else "")[:80]}
