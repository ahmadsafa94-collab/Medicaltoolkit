"""
Per-user book registry -- the single source of truth for "what books does
this user have." This backs BOTH the Book Shelf mini app and the chat's
/ask book-picker, so a book uploaded from either surface shows up on both.

A book gets an entry here the moment it's uploaded (from the chat's PDF
upload in bot.py, or the mini app's own uploader in webapp_api.py) --
chapter division and Q&A indexing are metadata attached to that SAME entry
later, not separate registrations. This is a deliberate change from the
registry's earlier shape, where an entry was only created once a book had
already been indexed for Q&A: now that the Book Shelf needs to show every
uploaded book (indexed or not, divided into chapters or not), "uploaded"
has to be the moment of registration, and everything else is just fields
that fill in over time.

One consequence: the original PDF at pdf_path is now kept indefinitely
(never auto-deleted after indexing, unlike the old design), since the
Book Shelf's "Read", "Divide into chapters", "Summarize", and "Quiz"
features all need the actual file, not just its embeddings. See bot.py and
webapp_api.py's docstrings for where that file lives and how it survives
each handler's own cleanup step.

Persisted per-user as a small JSON file -- this is registry metadata only
(title, page count, chapter boundaries, a Q&A-indexed flag), not the PDF
bytes or embeddings themselves; those live at pdf_path and in pdf_qa's
QA_INDEX_DIR respectively.
"""

import book_store
import json
import os
import time
import uuid

from config import STORAGE_DIR, VOYAGE_MODEL


def _registry_path(user_id: int) -> str:
    return os.path.join(STORAGE_DIR, str(user_id), "library.json")


def index_is_current(entry: dict) -> bool:
    """
    An index is only usable if it was built with the CURRENT embedding model:
    a question embedded by one model can't be compared with passages
    embedded by another. Indexes from before the model was recorded were
    built with voyage-4.
    """
    return entry.get("index_model", "voyage-4") == VOYAGE_MODEL


def _load(user_id: int) -> dict:
    path = _registry_path(user_id)
    if not os.path.exists(path):
        return {}
    try:
        with open(path) as f:
            registry = json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}
    # A stale index reads as "not searchable", so every screen offers
    # "Make searchable" again instead of failing at question time.
    for entry in registry.values():
        if entry.get("qa_indexed") and not index_is_current(entry):
            entry["qa_indexed"] = False
    return registry


def _save(user_id: int, registry: dict):
    path = _registry_path(user_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = path + ".tmp"
    with open(tmp_path, "w") as f:
        json.dump(registry, f)
    os.replace(tmp_path, path)  # atomic on POSIX


def add_book(
    user_id: int, title: str, pdf_path: str, page_count: int, source: str = "shelf",
    series: str | None = None, volume: int | None = None,
) -> str:
    """
    Register a newly-uploaded book. `source` is "chat" or "shelf" -- purely
    informational, in case the UI ever wants to show where a book came from.
    `series`/`volume`: one volume of a multi-volume book; the mini app shows
    the volumes together under the series title (see volume_fields).
    """
    registry = _load(user_id)
    book_id = uuid.uuid4().hex[:10]
    registry[book_id] = {
        "title": title,
        "pdf_path": pdf_path,
        "page_count": page_count,
        "uploaded_at": time.time(),
        "source": source,
        "chapters": None,           # list of {"title","start_page","end_page"} once divided
        "chapters_status": "none",  # "none" | "pending" | "done" | "error"
        "chapters_error": None,
        "qa_indexed": False,
        "num_chunks": 0,
        "bookmark_page": None,  # last page the user bookmarked in the reader, 1-indexed
        "cover_color": None,    # user-chosen hex color ("#rrggbb") for the shelf cover, or None for the default
        "series": series,       # the multi-volume book this is one volume of, or None
        "volume": volume,       # its volume number (1, 2, ...), or None
    }
    _save(user_id, registry)
    return book_id


MAX_VOLUME = 99


def volume_fields(series, volume) -> tuple[str | None, int | None]:
    """A clean (series, volume) pair from user input, or (None, None)."""
    series = " ".join(str(series or "").split())[:200]
    if isinstance(volume, str) and volume.strip().isdigit():
        volume = int(volume.strip())
    if not series or not isinstance(volume, int) or isinstance(volume, bool) or not 1 <= volume <= MAX_VOLUME:
        return None, None
    return series, volume


def volume_title(series: str, volume: int) -> str:
    return f"{series} — Volume {volume}"


def list_books(user_id: int) -> dict:
    """Return {book_id: entry, ...}, newest upload last (insertion order)."""
    return _load(user_id)


# Books delivered through the paid 📚 Request a Book flow are exempt from the
# free-plan shelf cap: the user paid real money for that specific book, so it
# must never be what pushes them over the limit or blocks their next upload.
# They still sit on the shelf like any other book -- they just don't count.
SHELF_LIMIT_EXEMPT_SOURCES = {"request", "shared"}

# A specialty-library book a user has opened gets an entry here too, under
# the SAME id as the shared book, with source="shared". That is what lets
# every per-book feature (reader, chapters, summaries, Ask AI, quizzes,
# flashcards, notes, bookmarks) work on it unchanged. The entry is only a
# reference: the file and the search index belong to shared_library, and
# removing the reference must never delete either (see webapp_api.delete_book).
SHARED_SOURCE = "shared"

# Fields owned by the shared book, refreshed from it on every access; all
# other fields (bookmark, chapters the user divided, cover colour) are the
# user's own.
_SHARED_FIELDS = ("title", "pdf_path", "page_count", "qa_indexed", "num_chunks", "index_model", "series", "volume")


def is_shared_ref(entry: dict | None) -> bool:
    return bool(entry) and entry.get("source") == SHARED_SOURCE


def usable_books(user_id: int) -> dict:
    """list_books without the specialty books this user has no plan for (subscriptions.book_access)."""
    import subscriptions  # lazy: keeps the import graph flat
    books = _load(user_id)
    if not any(is_shared_ref(b) for b in books.values()) or subscriptions.library_access(user_id):
        return books
    return {bid: b for bid, b in books.items() if not is_shared_ref(b) or subscriptions.book_access(user_id, bid)}


def usable_book(user_id: int, book_id: str) -> dict | None:
    """get_book, or None for a specialty book this user has no plan for."""
    import subscriptions
    book = _load(user_id).get(book_id)
    return None if is_shared_ref(book) and not subscriptions.book_access(user_id, book_id) else book


def unusable_text(user_id: int, book_id: str) -> str:
    """Why usable_book gave None, for the chat."""
    import subscriptions
    return subscriptions.LIBRARY_LOCKED if is_shared_ref(_load(user_id).get(book_id)) else "That book isn't available anymore."


def own_books(user_id: int) -> dict:
    """The user's own uploads/deliveries (no specialty references) -- what counts toward the shelf limit."""
    return {bid: b for bid, b in _load(user_id).items() if not is_shared_ref(b)}


def shelf_books(user_id: int) -> dict:
    """What 📚 My books shows: their own books, plus specialty books they added to their library."""
    return {bid: b for bid, b in _load(user_id).items() if not is_shared_ref(b) or b.get("in_library")}


def library_shared_ids(user_id: int) -> list[str]:
    """The specialty books this user added to their library."""
    return [bid for bid, b in _load(user_id).items() if is_shared_ref(b) and b.get("in_library")]


def set_in_library(user_id: int, book_id: str, shared: dict, on: bool) -> dict:
    """Show a specialty book in My books (or stop). Its bookmark, notes and chapters are kept either way."""
    entry = upsert_shared_ref(user_id, book_id, shared)
    if bool(entry.get("in_library")) != bool(on):
        registry = _load(user_id)
        registry[book_id]["in_library"] = bool(on)
        if on:
            registry[book_id]["added_to_library_at"] = time.time()
        _save(user_id, registry)
        entry = registry[book_id]
    return entry


def upsert_shared_ref(user_id: int, book_id: str, shared: dict) -> dict:
    """
    Make sure this user has an up-to-date reference to a shared book and
    return it. Writes only when something changed, since the reader calls
    this on every page-range request.
    """
    registry = _load(user_id)
    entry = registry.get(book_id)
    if entry is None:
        entry = {
            "uploaded_at": time.time(),
            "source": SHARED_SOURCE,
            "chapters": None,
            "chapters_status": "none",
            "chapters_error": None,
            "bookmark_page": None,
            "cover_color": None,
        }
    wanted = {k: shared.get(k) for k in _SHARED_FIELDS}
    wanted["qa_indexed"] = bool(shared.get("qa_indexed"))
    if shared.get("chapters") and not entry.get("chapters"):
        wanted["chapters"] = shared["chapters"]
        wanted["chapters_status"] = "done"
        wanted["chapters_error"] = None
    if book_id in registry and all(entry.get(k) == v for k, v in wanted.items()):
        return entry
    entry.update(wanted)
    registry[book_id] = entry
    _save(user_id, registry)
    return entry


def count_toward_shelf_limit(user_id: int) -> int:
    """
    How many of this user's books count against the free-plan shelf cap
    (see subscriptions.check_shelf_capacity). Kept here rather than at the
    call sites so the "which books count" rule has exactly one definition.
    """
    return sum(
        1 for book in _load(user_id).values() if book.get("source") not in SHELF_LIMIT_EXEMPT_SOURCES
    )


def get_book(user_id: int, book_id: str) -> dict | None:
    return _load(user_id).get(book_id)


def _update(user_id: int, book_id: str, **fields) -> bool:
    registry = _load(user_id)
    if book_id not in registry:
        return False
    registry[book_id].update(fields)
    _save(user_id, registry)
    return True


def set_chapters_pending(user_id: int, book_id: str) -> bool:
    return _update(user_id, book_id, chapters_status="pending", chapters_error=None)


def reset_chapters_status(user_id: int, book_id: str, status: str) -> bool:
    """After a cancelled division: back to what it was ("done" with its old chapters, or "none")."""
    return _update(user_id, book_id, chapters_status=status, chapters_error=None)


def set_chapters(user_id: int, book_id: str, chapters: list[dict]) -> bool:
    """chapters: [{"title": str, "start_page": int, "end_page": int}, ...], 1-indexed inclusive."""
    return _update(user_id, book_id, chapters=chapters, chapters_status="done", chapters_error=None)


def set_chapters_error(user_id: int, book_id: str, error: str) -> bool:
    return _update(user_id, book_id, chapters_status="error", chapters_error=error)


def mark_indexed(user_id: int, book_id: str, num_chunks: int) -> bool:
    return _update(user_id, book_id, qa_indexed=True, num_chunks=num_chunks, index_model=VOYAGE_MODEL)


def rename_book(user_id: int, book_id: str, new_title: str) -> bool:
    return _update(user_id, book_id, title=new_title)


def set_bookmark(user_id: int, book_id: str, page: int | None) -> bool:
    """page=None clears the bookmark."""
    return _update(user_id, book_id, bookmark_page=page)


def set_cover_color(user_id: int, book_id: str, color: str | None) -> bool:
    """color=None resets the cover to the default wood-gradient look."""
    return _update(user_id, book_id, cover_color=color)


# ---------------------------------------------------------------------------
# Ask AI (Q&A) conversation history -- lets the mini app's "🕘 History"
# button reopen a past conversation instead of every chat thread vanishing
# the moment the user leaves the Ask AI panel. Kept in its own per-book file
# (rather than inline on the book's registry entry) since full Q&A text
# across many sessions can grow much larger than the rest of a book's small
# metadata record, and there's no reason to round-trip it on every plain
# get_book()/list_books() call that doesn't need it.
# ---------------------------------------------------------------------------

MAX_QA_SESSIONS_PER_BOOK = 50   # oldest-updated sessions are dropped past this
MAX_TURNS_PER_QA_SESSION = 60   # oldest turns within one session are dropped past this


def _qa_sessions_path(user_id: int, book_id: str) -> str:
    return os.path.join(STORAGE_DIR, str(user_id), "qa_sessions", f"{book_id}.json")


def _load_qa_sessions(user_id: int, book_id: str) -> list[dict]:
    path = _qa_sessions_path(user_id, book_id)
    if not os.path.exists(path):
        return []
    try:
        with open(path) as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return []


def _save_qa_sessions(user_id: int, book_id: str, sessions: list[dict]) -> None:
    path = _qa_sessions_path(user_id, book_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = path + ".tmp"
    with open(tmp_path, "w") as f:
        json.dump(sessions, f)
    os.replace(tmp_path, path)


def list_qa_sessions(user_id: int, book_id: str) -> list[dict]:
    """
    Lightweight summaries only (no turn text) -- newest-updated first -- for
    a history list UI. Use get_qa_session() to fetch one session's full turns.
    """
    sessions = _load_qa_sessions(user_id, book_id)
    sessions.sort(key=lambda s: s.get("updated_at", 0), reverse=True)
    summaries = []
    for s in sessions:
        turns = s.get("turns") or []
        summaries.append({
            "session_id": s["session_id"],
            "mode": s.get("mode", "single"),
            "started_at": s.get("started_at"),
            "updated_at": s.get("updated_at"),
            "turn_count": len(turns),
            "preview": turns[0]["question"][:80] if turns else "",
        })
    return summaries


def get_qa_session(user_id: int, book_id: str, session_id: str) -> dict | None:
    for s in _load_qa_sessions(user_id, book_id):
        if s.get("session_id") == session_id:
            return s
    return None


def append_qa_turn(
    user_id: int, book_id: str, session_id: str, mode: str, question: str, answer: str, sources: list
) -> dict:
    """
    Append one question/answer turn to `session_id`, creating that session
    if it doesn't exist yet. `session_id` is chosen client-side (see
    app.js) once per conversation thread -- every turn asked in the same
    thread lands in the same session, so the whole conversation (not just
    one exchange) is what "🕘 History" reopens later.
    """
    sessions = _load_qa_sessions(user_id, book_id)
    now = time.time()
    session = next((s for s in sessions if s.get("session_id") == session_id), None)
    if session is None:
        session = {"session_id": session_id, "mode": mode, "started_at": now, "updated_at": now, "turns": []}
        sessions.append(session)

    session["mode"] = mode
    session["updated_at"] = now
    session["turns"].append({"question": question, "answer": answer, "sources": sources})
    session["turns"] = session["turns"][-MAX_TURNS_PER_QA_SESSION:]

    sessions.sort(key=lambda s: s.get("updated_at", 0), reverse=True)
    sessions = sessions[:MAX_QA_SESSIONS_PER_BOOK]
    _save_qa_sessions(user_id, book_id, sessions)
    return session


def delete_qa_sessions_for_book(user_id: int, book_id: str) -> None:
    """Best-effort cleanup when the book itself is deleted -- avoids an orphaned history file."""
    try:
        os.remove(_qa_sessions_path(user_id, book_id))
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Quiz attempts -- backs the mini app's "🏁 End Test" summary and its
# "🕘 Quiz History" button, same rationale (and same per-book file, kept
# separate from the small registry entry) as the Q&A sessions above.
# ---------------------------------------------------------------------------

MAX_QUIZ_ATTEMPTS_PER_BOOK = 50  # oldest attempts are dropped past this


def touch_opened(user_id: int, book_id: str) -> None:
    """Remember when a book was last opened (at most one write every 10 minutes)."""
    entry = _load(user_id).get(book_id)
    if entry is not None and time.time() - (entry.get("last_opened") or 0) > 600:
        _update(user_id, book_id, last_opened=time.time())


WEAK_PERCENT = 60        # a quiz below this asks for another look at its chapters
WEAK_MIN_QUESTIONS = 3
WEAK_DAYS = 30


def today(user_id: int) -> dict:
    """
    {"due": [{book_id, title, count}], "due_total", "last_book": {book_id, title, page} | None,
     "weak": [{book_id, title, chapter, percentage}]} over the books this user can use. "weak": chapters whose LATEST quiz
    in the last WEAK_DAYS days was below WEAK_PERCENT (a better quiz on the same chapters takes them off).
    """
    import flashcards  # lazy: keeps the import graph flat
    books = usable_books(user_id)
    due, weak, last = [], [], None
    since = time.time() - WEAK_DAYS * 86400
    for bid, b in books.items():
        n = flashcards.count_due(user_id, bid)
        if n:
            due.append({"book_id": bid, "title": b["title"], "count": n})
        if b.get("last_opened") and not is_shared_ref(b) and (last is None or b["last_opened"] > last[0]):
            last = (b["last_opened"], {"book_id": bid, "title": b["title"], "page": b.get("bookmark_page")})
        seen = set()
        for a in list_quiz_attempts(user_id, bid):       # newest first
            if (a["created_at"] or 0) < since:
                break
            if a["total"] < WEAK_MIN_QUESTIONS or not a["chapter_titles"]:
                continue
            chapters = tuple(sorted(a["chapter_titles"]))
            if chapters in seen:
                continue
            seen.add(chapters)
            if a["percentage"] < WEAK_PERCENT:
                more = len(chapters) - 1
                weak.append({"book_id": bid, "title": b["title"], "percentage": round(a["percentage"]),
                             "chapter": a["chapter_titles"][0] + (f" and {more} more" if more else "")})
    due.sort(key=lambda d: -d["count"])
    weak.sort(key=lambda w: w["percentage"])
    return {"due": due[:3], "due_total": sum(d["count"] for d in due), "last_book": last and last[1], "weak": weak[:2]}


def _quiz_attempts_path(user_id: int, book_id: str) -> str:
    return os.path.join(STORAGE_DIR, str(user_id), "quiz_attempts", f"{book_id}.json")


def _load_quiz_attempts(user_id: int, book_id: str) -> list[dict]:
    path = _quiz_attempts_path(user_id, book_id)
    if not os.path.exists(path):
        return []
    try:
        with open(path) as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return []


def _save_quiz_attempts(user_id: int, book_id: str, attempts: list[dict]) -> None:
    path = _quiz_attempts_path(user_id, book_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = path + ".tmp"
    with open(tmp_path, "w") as f:
        json.dump(attempts, f)
    os.replace(tmp_path, path)


def list_quiz_attempts(user_id: int, book_id: str) -> list[dict]:
    """Lightweight summaries only (no questions) -- newest first -- for a history list UI."""
    attempts = _load_quiz_attempts(user_id, book_id)
    attempts.sort(key=lambda a: a.get("created_at", 0), reverse=True)
    return [
        {
            "attempt_id": a["attempt_id"],
            "created_at": a.get("created_at"),
            "difficulty": a.get("difficulty"),
            "chapter_titles": a.get("chapter_titles", []),
            "total": a.get("total", 0),
            "correct_count": a.get("correct_count", 0),
            "percentage": a.get("percentage", 0),
        }
        for a in attempts
    ]


def get_quiz_attempt(user_id: int, book_id: str, attempt_id: str) -> dict | None:
    for a in _load_quiz_attempts(user_id, book_id):
        if a.get("attempt_id") == attempt_id:
            return a
    return None


def save_quiz_attempt(user_id: int, book_id: str, attempt: dict) -> dict:
    """
    `attempt` is a fully-formed record (attempt_id, created_at, difficulty,
    chapter_titles, questions, answers, correct_count, total, percentage --
    see webapp_api.py's save_quiz_attempt_endpoint, which computes the score
    server-side rather than trusting the client's own tally). Stored
    wholesale so "🕘 Quiz History" can show a full read-only review later,
    not just the score.
    """
    attempts = _load_quiz_attempts(user_id, book_id)
    attempts.append(attempt)
    attempts.sort(key=lambda a: a.get("created_at", 0), reverse=True)
    attempts = attempts[:MAX_QUIZ_ATTEMPTS_PER_BOOK]
    _save_quiz_attempts(user_id, book_id, attempts)
    return attempt


def delete_quiz_attempts_for_book(user_id: int, book_id: str) -> None:
    """Best-effort cleanup when the book itself is deleted -- avoids an orphaned history file."""
    try:
        os.remove(_quiz_attempts_path(user_id, book_id))
    except OSError:
        pass


def remove_book(user_id: int, book_id: str, delete_file: bool = False) -> bool:
    """
    delete_file=True also best-effort deletes the underlying PDF -- only
    pass that for an explicit user-initiated "remove from shelf," never for
    a background job's own error handling (a failed chapter-division or
    indexing attempt should leave the book on the shelf, just not divided/
    indexed, so the user can retry -- it should never make the book vanish).
    """
    registry = _load(user_id)
    if book_id not in registry:
        return False
    entry = registry.pop(book_id)
    _save(user_id, registry)
    if delete_file:
        try:
            os.remove(entry["pdf_path"])
        except OSError:
            pass  # evicted to the bucket, or already gone
        book_store.delete_async(entry["pdf_path"])
    return True
