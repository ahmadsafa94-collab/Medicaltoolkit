"""
Is a customer's upload a book the specialty library already has?

Everyone on a plan can read the specialty books, so such a customer uploading their own
copy of one only takes space (and is refused, pointing them to it). Three
ways to recognise it:

  1. the same file: SHA-256 equal to a library book's (stored on each
     library book when it is added; older ones are filled in by
     backfill_hashes() for files the server has on its disk)
  2. the title the customer gave, or the file name
  3. the title printed in the book itself, which the medical check
     (book_check.check) reads from its opening pages

Titles are compared as sets of significant words, with edition, volume and
year words removed, so "Harrison's Principles of Internal Medicine 21st
edition.pdf" matches the library's "Harrison's Principles of Internal
Medicine". A library title needs at least two significant words to match
anything, so a book called just "Pediatrics" can't block every upload with
that word in it.
"""

import hashlib
import logging
import os
import re
import threading

import shared_library

logger = logging.getLogger(__name__)

_STOP = {
    "the", "of", "and", "a", "an", "in", "for", "to", "with", "on", "at", "by", "&", "edition", "ed", "edn",
    "volume", "vol", "vols", "part", "book", "textbook", "pdf", "ebook", "e-book", "copy", "final", "new",
    "first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth",
}
_ORDINAL_RE = re.compile(r"^\d+(st|nd|rd|th|e|ed|edn)?$|^(19|20)\d\d$|^[ivxlc]+$")


def words(title: str) -> set[str]:
    """Significant words of a title: lower case, no possessives, editions, volumes or years."""
    text = (title or "").lower()
    text = re.sub(r"\.pdf$", "", text)
    text = text.replace("’", "'").replace("_", " ")
    text = re.sub(r"'s\b", "", text)
    out = set()
    for w in re.split(r"[^a-z0-9\-]+", text):
        w = w.strip("-")
        if len(w) < 2 or w in _STOP or _ORDINAL_RE.match(w):
            continue
        if len(w) > 4 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]  # "Harrisons" = "Harrison's", "diseases" = "disease"
        out.add(w)
    return out


def _title_matches(candidate: set[str], library_title: str) -> bool:
    lib = words(library_title)
    if len(lib) < 2 or not candidate:
        return False
    # Every significant word of the library title is in the upload's (only for
    # titles of 3+ words: "Clinical Medicine" is inside too many other titles).
    if len(lib) >= 3 and lib <= candidate:
        return True
    # A shortened name of it ("harrison internal medicine" for "Harrison's
    # Principles of Internal Medicine"): 3+ words, all in the title, most of it.
    if len(candidate) >= 3 and candidate <= lib and len(candidate) / len(lib) >= 0.75:
        return True
    overlap = len(lib & candidate) / len(lib | candidate)
    return overlap >= 0.8


def file_hash(path: str) -> str | None:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
        return h.hexdigest()
    except OSError:
        return None


def find(titles: list[str], pdf_path: str | None = None) -> dict | None:
    """
    The library book this upload duplicates, or None:
    {"book_id", "title", "specialty", "how"} -- how is "file" or "title".
    titles: the names to compare (given title, file name, title read from the book).
    """
    books = shared_library.list_books()
    if not books:
        return None
    if pdf_path:
        digest = file_hash(pdf_path)
        if digest:
            for bid, b in books.items():
                if b.get("sha256") == digest:
                    return {"book_id": bid, "title": b["title"], "specialty": b.get("specialty"), "how": "file"}
    for t in titles:
        cand = words(t)
        if len(cand) < 2:
            continue
        for bid, b in books.items():
            names = [b["title"]] + ([b["series"]] if b.get("series") else [])
            if any(_title_matches(cand, n) for n in names):
                return {
                    "book_id": bid, "title": b.get("series") or b["title"], "specialty": b.get("specialty"),
                    "how": "title",
                }
    return None


def message(dup: dict) -> str:
    where = f" in Specialty books → {dup['specialty']}" if dup.get("specialty") else " in Specialty books"
    return (
        f"“{dup['title']}” is already available{where}, with your plan. There's no need to upload it: "
        "open it from there, or add it to My books."
    )


def backfill_hashes() -> None:
    """Fill in the SHA-256 of library books added before hashes were stored (files on this disk only). Blocking."""
    done = 0
    for bid, b in list(shared_library.list_books().items()):
        if b.get("sha256") or not b.get("pdf_path") or not os.path.exists(b["pdf_path"]):
            continue
        digest = file_hash(b["pdf_path"])
        if digest:
            shared_library.set_hash(bid, digest)
            done += 1
    if done:
        logger.info("Stored file hashes for %d specialty book(s)", done)


def start_backfill() -> None:
    threading.Thread(target=backfill_hashes, name="book-hash-backfill", daemon=True).start()
