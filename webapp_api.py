"""
Backend API for the Book Shelf Telegram Mini App (webapp/ static files).

Built on Starlette directly (the ASGI toolkit FastAPI itself wraps) rather
than FastAPI -- this keeps the dependency list to starlette + uvicorn +
python-multipart, all pure-Python/well-established packages, and every
request/response here is small and explicit enough that FastAPI's
pydantic-request-model sugar wouldn't save much. Validation is done by hand,
the same explicit style already used throughout this codebase (see
pdf_processor.detect_chapters, quiz_ai.generate_quiz).

Runs as an ASGI app inside the SAME process as the chat bot (see bot.py's
main()), sharing one asyncio event loop and one filesystem -- there is no
separate deployment or shared-storage problem to solve, since this is just
another coroutine running alongside dp.start_polling(bot).

Every endpoint authenticates via webapp_auth.validate_init_data() using the
"X-Telegram-Init-Data" header the frontend attaches to every request (see
webapp/app.js's api() helper) -- there is no other session mechanism, and a
request without a valid, freshly-signed initData is always rejected before
touching any user's books.

Long-running AI actions (chapter division, Q&A indexing, summarizing, quiz
generation) run as background asyncio tasks tracked in an in-memory job
table, polled via GET /api/books/{book_id}/jobs/{job_type} -- the mini
app's fetch calls that kick these off return immediately rather than
holding one HTTP request open for however long a multi-minute job takes.
"""

import book_check
import calculators
import patients
import case_practice
import case_voice
import book_store
import cost_ledger
import job_cancel
import asyncio
import urllib.parse
import contextvars
import logging
import os
import tempfile
import json
import threading
import re
import shutil
import time
import uuid

from aiogram.exceptions import TelegramAPIError
from aiogram.types import BufferedInputFile
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import RedirectResponse, FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

import anki_export
import answer_trial
import ask_sessions
import book_requests
import chapter_ai
import covers
import flashcards
import library
import language as language_mod
import notes
import pdf_export
import accounts
import ai_reuse
import reader_tools
import recommended_books
import pdf_qa
import quiz_ai
import sample_book
import shared_library
import subscriptions
import checkout
import signup
import web_guest
import panel_link  # 🔐 the owner's admin panel: dashboard numbers and the Telegram-admin lock
import drug_lookup
import drug_qa
import interaction_ai
import interaction_db
import drug_reference
import web_sources
import name_resolver
from bot_instance import bot as tg_bot
from chapter_flow import build_chapter_ai_kb
from config import (
    ADMIN_USER_IDS,
    ANTHROPIC_API_KEY,  # noqa: F401 -- imported so a missing key fails fast at startup, same as bot.py
    ASK_TIMEOUT_SECONDS,
    BOOK_SUMMARY_TIMEOUT_SECONDS,
    CHAPTER_DIVISION_TIMEOUT_SECONDS,
    CHAPTER_SUMMARY_TIMEOUT_SECONDS,
    MAX_BOOK_SUMMARY_PAGES,
    FLASHCARD_GENERATION_TIMEOUT_SECONDS,
    MAX_BOOK_PAGES,
    MAX_SHELF_UPLOAD_BYTES,
    WEB_TRIAL_MAX_UPLOAD_MB,
    MAX_SHELF_UPLOAD_PAGES,
    QA_INDEXING_TIMEOUT_SECONDS,
    scaled_timeout,
    QUIZ_GENERATION_TIMEOUT_SECONDS,
    SALES_BOT_NAME,
    SALES_BOT_USERNAME,
    SEND_CHAPTER_FILES_TIMEOUT_SECONDS,
    STORAGE_DIR,
    CREDIT_PACKS,
    TIER_ORDER,
    TIERS,
    IMD_GIFT_DAYS,
)
from paths import safe_pdf_filename, unique_path, user_dir
from pdf_processor import (
    ChapterDetectionError,
    compute_chapter_ranges,
    open_check,
    detect_chapters_cached,
    split_pdf_by_chapters,
)
from telegram_helpers import send_documents_by_chat_id
from webapp_auth import AuthError, validate_init_data

logger = logging.getLogger(__name__)


class ApiError(HTTPException):
    """
    Same as Starlette's HTTPException, spelled locally for readability at call
    sites. `limit`: a plan limit the caller hit (see _limit_info), answered as
    {"detail", "limit", "limit_feature"} so the app shows its plans sheet.
    """

    def __init__(self, status_code: int, detail=None, headers=None, limit: str | None = None):
        super().__init__(status_code=status_code, detail=detail, headers=headers)
        self.limit = limit


def _limit_info(exc: BaseException) -> dict:
    """
    {"limit": code, "limit_feature": feature} for an error that is a plan limit
    (else {}). Codes: quota (a guest's daily/weekly cap), network (a website
    guest's network used today's guest allowance), credits (a plan's credits),
    feature (not in the plan: multi-book), shelf, guest_mode (uploads:
    not for guests), plan (needs a plan), guest_sessions
    (too many guest starts). Most come from the subscriptions exception the
    ApiError was raised while handling (its __context__), so no call site has
    to say it twice.
    """
    explicit = getattr(exc, "limit", None)
    if explicit:
        return {"limit": explicit}
    seen, cur = 0, exc.__cause__ or exc.__context__
    while cur is not None and seen < 5:
        if isinstance(cur, subscriptions.TooManyAtOnce):
            return {}
        if isinstance(cur, subscriptions.GuestNetworkLimit):
            return {"limit": "network", "limit_feature": cur.feature}
        if isinstance(cur, subscriptions.CreditsExhausted):
            return {"limit": "credits"}
        if isinstance(cur, subscriptions.QuotaExceeded):
            return {"limit": "quota", "limit_feature": getattr(cur, "feature", None)}
        if isinstance(cur, subscriptions.FeatureNotInPlan):
            return {"limit": "feature", "limit_feature": cur.feature}
        if isinstance(cur, subscriptions.ShelfLimitReached):
            return {"limit": "shelf"}
        cur, seen = cur.__cause__ or cur.__context__, seen + 1
    return {}


async def _api_error_handler(request: Request, exc: HTTPException):
    request.state.error_detail = exc.detail  # for the account activity log
    # A person who opened a wrong address gets a page (owner, 24 Dec 2026); the app, /api/ and files keep the JSON
    if (exc.status_code == 404 and request.method in ("GET", "HEAD") and not request.url.path.startswith("/api/")
            and "text/html" in request.headers.get("accept", "")):
        return FileResponse(os.path.join(_SITE_DIR, "404.html"), status_code=404, media_type="text/html",
                            headers={"Cache-Control": "no-cache"})
    body = {"detail": exc.detail}
    if exc.status_code in (402, 403, 429):
        body.update(_limit_info(exc))
        if body.get("limit"):
            import funnel   # 📊 "hit a limit" (uploads in guest mode come only through here)
            funnel.record(_request_user_id.get(), "limit")
    return JSONResponse(body, status_code=exc.status_code)


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

# The signed-in user of the request being handled. Jobs started from it
# (asyncio tasks and to_thread calls copy the context) see the same value,
# which is what scopes a specialty book's jobs to the user who started them.
_request_user_id: contextvars.ContextVar = contextvars.ContextVar("request_user_id", default=None)


def _bearer_token(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    return auth[7:].strip() if auth[:7].lower() == "bearer " else ""


_VISIT_RATE: dict = {}


async def visit_endpoint(request: Request):
    """POST /api/visit {view, ch}: 📊 one open of the page or one screen shown (visits.py). No sign-in needed; the
    person is counted by their Telegram id or account when the usual header is there, else by address and browser
    (hashed with a daily salt, never stored). Admins aren't counted. Always 204."""
    import visits
    ip = panel_link._client_ip(request)
    now = time.monotonic()
    hits = [t for t in _VISIT_RATE.get(ip, []) if now - t < 60]
    if len(hits) >= 60:
        return Response(status_code=204)
    _VISIT_RATE[ip] = hits + [now]
    if len(_VISIT_RATE) > 5000:
        _VISIT_RATE.clear()
    try:
        body = await request.json()
    except Exception:
        return Response(status_code=204)
    if not isinstance(body, dict):
        return Response(status_code=204)
    view = "open" if body.get("view") == "open" else visits.view_name(body.get("view"))
    if not view:
        return Response(status_code=204)
    who, channel = None, "website"
    try:
        if request.headers.get("x-telegram-init-data"):
            tg = validate_init_data(request.headers.get("x-telegram-init-data", ""))
            who, channel = tg.get("id"), "miniapp"
        elif _bearer_token(request):
            session = accounts.web_session(_bearer_token(request))
            who = session["uid"] if session else None
    except Exception:
        who = None
    if who is not None and subscriptions.is_admin(who):
        return Response(status_code=204)
    if view == "plans" and who is not None:
        import funnel   # 📊 the app's plans sheet was shown to this person
        funnel.record(who, "plans")
    visits.record(channel, view, who if who is not None else ip + "|" + (request.headers.get("user-agent") or "")[:200])
    return Response(status_code=204)


def require_user(request: Request) -> dict:
    """
    Who is calling. user["id"] is the id their data is stored and counted
    under: an account's data id whichever way it is used (accounts.data_uid),
    else the Telegram id (guests, a Telegram user's own Premium, the admin).
    user["tg_id"] is the real Telegram account, or None: only for what is
    about the Telegram person -- sending a message (_chat_id), logging in
    and out. Never send to user["id"].
    """
    token = _bearer_token(request)
    if token:
        # The website / Android app: a session from logging in with the
        # account's username and password (accounts.web_login).
        session = accounts.web_session(token)
        if session is None:
            raise ApiError(status_code=401, detail="Your sign-in has expired. Please log in again.")
        user = {"id": session["uid"], "username": session["username"], "web": True, "tg_id": session.get("tg")}
        if (accounts.account(session["username"]) or {}).get("access") == "free":
            web_guest.current_ip.set(_client_ip(request))   # a free account's AI also counts for its network
    elif not request.headers.get("x-telegram-init-data") and request.headers.get(web_guest.HEADER) == "1":
        # The website in guest mode (web_guest.py): an anonymous guest id from a signed cookie, guest tier only.
        gid = web_guest.read_cookie(request.cookies.get(web_guest.COOKIE_NAME, ""))
        if gid is None:
            raise ApiError(status_code=401, detail="Your guest visit has ended. Continue as a guest again, or log in.")
        user = {"id": gid, "username": None, "web": True, "guest": True, "tg_id": None}
        web_guest.current_ip.set(_client_ip(request))
    else:
        init_data = request.headers.get("x-telegram-init-data", "")
        try:
            user = dict(validate_init_data(init_data))
        except AuthError as e:
            raise ApiError(status_code=401, detail=str(e))
        user["tg_id"] = user["id"]
        user["id"] = accounts.data_uid(user["tg_id"])
    # Same gate as the bot's _block_gate middleware: a blocked user must not
    # keep using the mini app (which calls the same paid AI features). Both
    # the Telegram person and the account's data id can be blocked.
    tg_id = user.get("tg_id")
    if not subscriptions.is_admin(user["id"]) and (
        subscriptions.is_blocked(user["id"]) or (tg_id and tg_id != user["id"] and subscriptions.is_blocked(tg_id))
    ):
        raise ApiError(status_code=403, detail="Your access to this bot has been suspended.")
    _request_user_id.set(user["id"])
    # 📥 an admin's own call: what it sends him is an answer, not a panel Inbox item
    panel_link.mark_owner(subscriptions.is_admin(user["id"]) or bool(tg_id and subscriptions.is_admin(tg_id)))
    cost_ledger.current_user.set(user["id"])  # every AI call made for this request is charged to them
    request.state.user_id = user["id"]  # for the account activity log (AccountLogMiddleware)
    return user


def _person_id(user: dict) -> int:
    """The id the admin is shown for this caller (and can /replyuser to): their Telegram id when there is one."""
    return _chat_id(user) or user["id"]


def _chat_id(user: dict) -> int | None:
    """The Telegram chat to send this caller a message or file in, or None (website only). Never a data id."""
    tg_id = user.get("tg_id")
    return int(tg_id) if tg_id and not accounts.is_data_id(tg_id) else None


# ---------------------------------------------------------------------------
# In-memory background job tracking (single process -- see module docstring)
# ---------------------------------------------------------------------------

_jobs: dict[tuple, dict] = {}
_JOB_KEEP_SECONDS = 3600          # a finished job's result is dropped after this
_TIMEOUT_COOLDOWN_SECONDS = 600   # see start_job
_cancel_flags: dict[tuple, threading.Event] = {}   # the running job of each key: see cancel_job, job_cancel.py
_stopping: set = set()                             # keys whose cancelled job is still finishing its last step


def _job_key(book_id: str, job_type: str) -> tuple:
    """
    One job per book and type -- except on a specialty book, which many
    users share: there every user's summary/quiz/flashcards job is their
    own (they used to see, and even act on, each other's results). Only
    indexing a specialty book is one job for everyone.
    """
    if job_type != "index" and shared_library.is_shared_id(book_id):
        return (book_id, job_type, _request_user_id.get())
    return (book_id, job_type)


def _prune_jobs() -> None:
    now = time.time()
    for key, job in list(_jobs.items()):
        if job.get("status") != "running" and now - job.get("finished_at", now) > _JOB_KEEP_SECONDS:
            _jobs.pop(key, None)


def forget_jobs(book_id: str) -> None:
    """Drop every finished job of a deleted book (a running one finishes and expires on its own)."""
    for key in [k for k, j in _jobs.items() if k[0] == book_id and j.get("status") != "running"]:
        _jobs.pop(key, None)


def start_job(book_id: str, job_type: str, coro) -> bool:
    """
    Run `coro` (an awaitable, not yet started) as a background task, tracked
    in _jobs so the frontend can poll instead of holding a connection open.
    Returns False without starting anything if a job of this type is
    already running for this book (the frontend should disable the
    triggering button while status == "running").
    """
    _prune_jobs()
    key = _job_key(book_id, job_type)
    previous = _jobs.get(key, {})
    if previous.get("status") == "running":
        coro.close()
        return False
    # A timed-out job's worker thread can't be stopped and keeps running in
    # the background; starting the same job again at once would stack them
    # (each still making its AI call, uncharged after the refund).
    if previous.get("timed_out") and time.time() - previous.get("finished_at", 0) < _TIMEOUT_COOLDOWN_SECONDS:
        coro.close()
        raise ApiError(
            status_code=429,
            detail="The last attempt is still finishing in the background. Please try again in a few minutes.",
        )
    # Sending chapter files again while the cancelled run still cleans up its folder would lose the new files.
    if job_type == "send_chapters" and key in _stopping:
        coro.close()
        raise ApiError(status_code=429, detail="The cancelled one is still stopping. Please try again in a few seconds.")
    # Who started it: the app lists a user's jobs (GET /api/jobs) so work
    # started on one screen is picked up again after they leave it.
    owner = {"user_id": _request_user_id.get(), "book_id": book_id, "type": job_type}
    _jobs[key] = {"status": "running", "result": None, "error": None, "progress": None, "started_at": time.time(), **owner}
    flag = _cancel_flags[key] = threading.Event()

    async def runner():
        job_cancel.bind(flag)
        try:
            result = await coro
            outcome = {"status": "done", "result": result, "error": None}
        except job_cancel.JobCancelled:
            outcome = None
        except Exception as e:
            if not flag.is_set():
                logger.exception("Background job %s failed", key)
            outcome = {"status": "error", "result": None, "error": _job_error_text(e),
                       "timed_out": isinstance(e, asyncio.TimeoutError)}
        finally:
            if _cancel_flags.get(key) is flag:
                _cancel_flags.pop(key, None)
                _stopping.discard(key)
        # A cancelled job already shows as cancelled (or the same work was started again since): nothing to report.
        if outcome is not None and not flag.is_set():
            _jobs[key] = {"progress": None, "finished_at": time.time(), **outcome, **owner}

    # Held in a set: asyncio keeps only a weak reference to a bare
    # create_task(), so an unreferenced job could be garbage-collected
    # mid-run and simply vanish, leaving the job "running" forever.
    task = asyncio.create_task(runner())
    _running_tasks.add(task)
    task.add_done_callback(_running_tasks.discard)
    return True


_running_tasks: set = set()


def _job_error_text(e: Exception) -> str:
    """
    What a failed job shows the user. The errors this module raises on
    purpose (RuntimeError / ChapterDetectionError with a written message)
    pass through; anything else is an unexpected crash whose text -- a
    Python or API error string -- means nothing to a student, so it is
    logged (above) and replaced.
    """
    if isinstance(e, asyncio.TimeoutError):
        return "That took too long and was stopped. Nothing was used from your allowance -- please try again."
    if isinstance(e, (RuntimeError, ChapterDetectionError)) and str(e):
        return str(e)
    return "Something went wrong on our side. Nothing was used from your allowance -- please try again."


def start_metered_job(book_id: str, job_type: str, coro, user_id: int, feature: str, units: int = 1) -> bool:
    """
    start_job() for a job that spends the user's daily allowance. The units
    are taken up front (so a free user out of allowance gets a 402 now, not
    a failed job later) and given back if the job fails, times out, or was
    never started because the same job was already running -- a failed or
    refused request must not cost anything.
    """
    try:
        subscriptions.begin_action(user_id)
    except subscriptions.QuotaExceeded as e:
        coro.close()
        raise ApiError(status_code=429, detail=str(e))
    try:
        subscriptions.consume(user_id, feature, units)
    except subscriptions.QuotaExceeded as e:
        subscriptions.end_action(user_id)
        coro.close()
        raise ApiError(status_code=402, detail=str(e))

    async def refunding():
        try:
            result = await coro
            job_cancel.check()   # cancelled during its last step: not counted, like any other cancelled job
            return result
        except BaseException:
            subscriptions.refund(user_id, feature, units)
            raise
        finally:
            subscriptions.end_action(user_id)

    wrapper = refunding()
    try:
        started = start_job(book_id, job_type, wrapper)
    except ApiError:
        coro.close()
        subscriptions.refund(user_id, feature, units)
        subscriptions.end_action(user_id)
        raise
    if not started:
        coro.close()
        subscriptions.refund(user_id, feature, units)
        subscriptions.end_action(user_id)
    return started


def _valid_chapter_indices(raw, chapters: list) -> list[int]:
    """Whole numbers within the book's chapters, each once, in order (no -1, True, or 20,000 duplicates)."""
    if not isinstance(raw, list) or not raw:
        raise ApiError(status_code=400, detail="Select at least one chapter.")
    out = []
    for i in raw:
        if type(i) is not int or not (0 <= i < len(chapters)):
            raise ApiError(status_code=400, detail="Invalid chapter_indices.")
        if i not in out:
            out.append(i)
    return out


# The longest page range one summary or flashcard request may cover: a
# whole-book summary already exists for more.
MAX_PAGE_RANGE = 300


def _valid_page_range(body: dict, book: dict) -> tuple[int, int]:
    """(start_page, end_page) from the request: 1-indexed PDF pages, inclusive, inside the book."""
    start, end = body.get("start_page"), body.get("end_page")
    total = int(book.get("page_count") or 0)
    if type(start) is not int or type(end) is not int:
        raise ApiError(status_code=400, detail="Enter a first and a last page.")
    if start < 1 or (total and end > total):
        raise ApiError(status_code=400, detail=f"Pages must be between 1 and {total}.")
    if end < start:
        raise ApiError(status_code=400, detail="The last page must come after the first page.")
    if end - start + 1 > MAX_PAGE_RANGE:
        raise ApiError(status_code=400, detail=f"Choose at most {MAX_PAGE_RANGE} pages at a time.")
    return start, end


def _chapters_in_range(chapters: list, start: int, end: int) -> list[int]:
    """The chapters these pages overlap, so cards made from a page range still show under the chapter filter."""
    return [i for i, c in enumerate(chapters) if c["start_page"] <= end and c["end_page"] >= start]


def set_job_progress(book_id: str, job_type: str, progress) -> None:
    key = _job_key(book_id, job_type)
    if job_cancel.cancelled():  # a cancelled run finishing its last step: the same job may be running again by now
        return
    if _jobs.get(key, {}).get("status") == "running":  # not a straggler from an older run
        _jobs[key]["progress"] = progress


def get_job(book_id: str, job_type: str) -> dict | None:
    return _jobs.get(_job_key(book_id, job_type))


# ---------------------------------------------------------------------------
# Books: list / upload / detail / file
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Reusing finished AI work on library books (ai_reuse.py)
#
# A library book is the same file and the same chapters for every student,
# so a summary of its chapter 3 in English is the same request whoever
# sends it. Those results are kept and handed out again instead of being
# generated (and paid for) each time. A student's own uploads are never
# shared this way.
# ---------------------------------------------------------------------------

_QUIZ_POOL_SIZE = 20  # saved quizzes per (chapters, level, length, language) of a library book


def _reuse_key(book_id: str, *parts):
    """The reuse key for this request, or None when the book is not a library book."""
    return [book_id, *parts] if shared_library.is_shared_id(book_id) else None


def _chapter_spans(chapters: list[dict]) -> list:
    return [[c["title"], c["start_page"], c["end_page"]] for c in chapters]


async def _reuse_get(kind: str, key):
    return None if key is None else await asyncio.to_thread(ai_reuse.get, kind, key)


async def _reuse_put(kind: str, key, value) -> None:
    if key is not None:
        await asyncio.to_thread(ai_reuse.put, kind, key, value)


def _require_library(user_id: int, book_id: str) -> None:
    """A specialty book needs a plan (subscriptions.book_access; the sample book: also the free trial): 402, and the
    app shows the plans."""
    if not subscriptions.book_access(user_id, book_id):
        raise ApiError(status_code=402, detail=subscriptions.LIBRARY_LOCKED, limit="plan")


def _book_or_404(user_id: int, book_id: str) -> dict:
    """
    A book this user may use: one of their own, or a specialty-library book.
    A specialty book is served through the user's reference to it (created
    on first use, refreshed from the shared copy every time), so every
    per-book endpoint below works on it unchanged.
    """
    if shared_library.is_shared_id(book_id):
        shared = shared_library.get_book(book_id)
        if shared is None:
            # Removed from the library by the admin: drop the stale
            # reference (never the file -- it's already gone).
            library.remove_book(user_id, book_id, delete_file=False)
            raise ApiError(status_code=404, detail="This book was removed from the library.")
        _require_library(user_id, book_id)
        return library.upsert_shared_ref(user_id, book_id, shared)
    book = library.get_book(user_id, book_id)
    if book is None:
        raise ApiError(status_code=404, detail="Book not found.")
    return book


def _may_read(user_id: int, book_id: str) -> bool:
    """
    May this user see the book's own pages? Their uploads: yes. A specialty book is for asking and studying, never for
    reading (owner, 27 Dec 2026): its answers quote the passage and the page, the book itself opens for the admin only.
    """
    return not shared_library.is_shared_id(book_id) or subscriptions.is_admin(user_id)


READING_OFF = "The specialty books can't be opened to read. Ask them a question: the answer quotes the passage and its page."


def _readable_or_403(user_id: int, book_id: str) -> dict:
    """_book_or_404 for whatever hands out a book's pages or their text."""
    if not _may_read(user_id, book_id):
        raise ApiError(status_code=403, detail=READING_OFF)
    return _book_or_404(user_id, book_id)


def _public_book(user_id: int, book_id: str, book: dict) -> dict:
    """Strip the server-side pdf_path out of anything sent to the frontend."""
    out = {k: v for k, v in book.items() if k != "pdf_path"}
    out["book_id"] = book_id
    out["readable"] = _may_read(user_id, book_id)
    return out


async def list_books(request: Request):
    user = require_user(request)
    # Specialty books have their own shelf tab; ?all=1 (the Bookmarks list)
    # includes them, since a bookmark in one should be findable too.
    all_books = request.query_params.get("all") == "1"
    books = library.list_books(user["id"]) if all_books else library.shelf_books(user["id"])
    # shelf_limit/shelf_used let the mini app show the upgrade prompt on the
    # "+" button instead of letting a free user pick a file, upload it, and
    # only then be refused. null limit = unlimited (Premium). shelf_used is
    # sent rather than letting the client count books itself, since paid
    # 📚 Requested Books don't count toward the cap and that rule belongs in
    # one place (library.count_toward_shelf_limit). Enforcement still lives
    # in upload_book() -- this is only what the UI needs to be polite.
    return JSONResponse(
        {
            "books": [_public_book(user["id"], bid, b) for bid, b in books.items()],
            "shelf_limit": subscriptions.shelf_limit(user["id"]),
            "shelf_used": library.count_toward_shelf_limit(user["id"]),
            # Sent so the client's own pre-upload check can never drift
            # from the server's (it used to hardcode 200MB).
            "max_upload_mb": _upload_limit(user["id"]) // 1024 // 1024,
        }
    )


async def get_book(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    book = _book_or_404(user["id"], book_id)
    library.touch_opened(user["id"], book_id)
    return JSONResponse(_public_book(user["id"], book_id, book))


async def today(request: Request):
    """The shelf's Today section: flashcards due, the book to go on with, and chapters the last quizzes went badly on."""
    user = require_user(request)
    return JSONResponse(await asyncio.to_thread(library.today, user["id"]))


async def rename_book(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    if library.is_shared_ref(_book_or_404(user["id"], book_id)):
        raise ApiError(status_code=403, detail="Specialty-library books are named by the admin.")

    body = await _json_body(request)

    new_title = _text(body, "title", 300)
    if not new_title:
        raise ApiError(status_code=400, detail="Title can't be empty.")
    if len(new_title) > 200:
        raise ApiError(status_code=400, detail="Title is too long (200 characters max).")

    library.rename_book(user["id"], book_id, new_title)
    return JSONResponse(_public_book(user["id"], book_id, library.get_book(user["id"], book_id)))


_VALID_HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


async def set_cover_color(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    _book_or_404(user["id"], book_id)

    body = await _json_body(request)

    color = body.get("color")
    if color is not None and not (isinstance(color, str) and _VALID_HEX_COLOR.fullmatch(color)):
        raise ApiError(status_code=400, detail="Color must be a hex value like '#8a5a3c', or null to reset.")

    library.set_cover_color(user["id"], book_id, color)
    return JSONResponse(_public_book(user["id"], book_id, library.get_book(user["id"], book_id)))


async def delete_book(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    book = _book_or_404(user["id"], book_id)

    if library.is_shared_ref(book):
        # Only this user's reference (and their notes/history) goes; the
        # file, index and cover belong to the specialty library.
        library.remove_book(user["id"], book_id, delete_file=False)
        _delete_user_book_data(user["id"], book_id)
        return JSONResponse({"deleted": True, "book_id": book_id})

    library.remove_book(user["id"], book_id, delete_file=True)
    pdf_qa.delete_index(book_id)
    covers.delete_covers(book_id)
    _delete_user_book_data(user["id"], book_id)
    forget_jobs(book_id)
    return JSONResponse({"deleted": True, "book_id": book_id})


def _delete_user_book_data(user_id: int, book_id: str) -> None:
    """Everything of this user's that hangs off the book -- notes and flashcards too, which used to stay behind."""
    library.delete_qa_sessions_for_book(user_id, book_id)
    library.delete_quiz_attempts_for_book(user_id, book_id)
    case_practice.delete_for_book(user_id, book_id)
    notes.delete_notes_for_book(user_id, book_id)
    reader_tools.delete_highlights_for_book(user_id, book_id)
    flashcards.delete_deck(user_id, book_id)


async def set_bookmark(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    book = _readable_or_403(user["id"], book_id)

    body = await _json_body(request)

    page = body.get("page")
    if page is not None:
        if not isinstance(page, int) or isinstance(page, bool) or not (1 <= page <= book["page_count"]):
            raise ApiError(status_code=400, detail="Invalid page number.")

    library.set_bookmark(user["id"], book_id, page)
    return JSONResponse(_public_book(user["id"], book_id, library.get_book(user["id"], book_id)))


def _safe_remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


async def upload_book(request: Request):
    user = require_user(request)
    user_id = user["id"]

    # Free-plan shelf cap, before a byte of the body is read: app.js also
    # checks this before opening the file picker, but that's a convenience,
    # not the enforcement -- the client can't be trusted, and anyone can
    # POST here directly. The slot is reserved for the whole upload, so
    # several uploads started together can't all pass a check none of them
    # has been counted in yet.
    try:
        slot = subscriptions.shelf_slot(user_id, library.count_toward_shelf_limit(user_id))
        slot.__enter__()
    except subscriptions.ShelfLimitReached as e:
        raise ApiError(status_code=402, detail=str(e))
    try:
        return await _receive_upload(request, user_id)
    finally:
        slot.__exit__(None, None, None)


async def _receive_upload(request: Request, user_id: int):
    dest_path, page_count, form, filename = await _save_uploaded_pdf(
        request, os.path.join(user_dir(user_id), "library"), _upload_limit(user_id)
    )
    book_title = (form.get("title") or "").strip() or os.path.splitext(filename)[0] or "Untitled book"
    book_id = library.add_book(user_id, book_title, dest_path, page_count, source="shelf")
    book_store.upload_async(dest_path)  # the lasting copy, in the bucket
    return JSONResponse(_public_book(user_id, book_id, library.get_book(user_id, book_id)))


def _upload_limit(user_id) -> int:
    """The most bytes one book upload may have: MAX_SHELF_UPLOAD_BYTES, or for a website guest or a free account (their free trial)
    WEB_TRIAL_MAX_UPLOAD_MB, whichever is lower."""
    if accounts.is_guest_id(user_id) or (accounts.linked_account(int(user_id)) or {}).get("access") == "free":
        return min(MAX_SHELF_UPLOAD_BYTES, WEB_TRIAL_MAX_UPLOAD_MB * 1024 * 1024)
    return MAX_SHELF_UPLOAD_BYTES


async def _save_uploaded_pdf(request: Request, dest_dir: str, max_bytes: int = MAX_SHELF_UPLOAD_BYTES) -> tuple[str, int, object, str]:
    """
    Receive one multipart PDF into dest_dir, enforcing the size and page
    limits. Returns (saved path, page count, the parsed form, safe filename).
    Shared by the personal shelf upload and the admin's specialty-library
    upload so both get exactly the same checks.
    """
    # Content-Length is required, and checked before request.form() runs:
    # Starlette spools the WHOLE multipart body to a temp file inside
    # form(), so a body with no length header was written to disk in full
    # before the size loop below ever saw it. Browsers (and Telegram's
    # WebView) always send it for a FormData upload.
    limit_mb = max_bytes // 1024 // 1024
    content_length = request.headers.get("content-length")
    if not (content_length and content_length.isdigit()):
        raise ApiError(status_code=411, detail="Upload rejected: missing file size. Please try again.")
    if int(content_length) > max_bytes + 1_000_000:
        raise ApiError(status_code=413, detail=f"That file is over the {limit_mb}MB limit.")

    form = await request.form()
    upload = form.get("file")
    if upload is None or not hasattr(upload, "read"):
        raise ApiError(status_code=400, detail="No file uploaded (expected a 'file' form field).")

    os.makedirs(dest_dir, exist_ok=True)
    filename = safe_pdf_filename(upload.filename)
    dest_path = unique_path(os.path.join(dest_dir, filename))

    total = 0
    try:
        with open(dest_path, "wb") as out:
            while True:
                chunk = await upload.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise ApiError(status_code=413, detail=f"That file is over the {limit_mb}MB limit.")
                # Off the event loop: at hundreds of MB, writing inline
                # would stall every other request (and the bot) meanwhile.
                await asyncio.to_thread(out.write, chunk)
    except ApiError:
        _safe_remove(dest_path)
        raise
    except Exception:
        logger.exception("Mini app upload failed while receiving the file")
        _safe_remove(dest_path)
        raise ApiError(status_code=400, detail="The upload was interrupted. Please try again.")

    if total == 0:
        _safe_remove(dest_path)
        raise ApiError(status_code=400, detail="That file was empty.")

    try:
        page_count = await asyncio.to_thread(open_check, dest_path)
    except ChapterDetectionError as e:
        _safe_remove(dest_path)
        raise ApiError(status_code=400, detail=str(e))

    if page_count > MAX_SHELF_UPLOAD_PAGES:
        _safe_remove(dest_path)
        raise ApiError(
            status_code=400,
            detail=f"This PDF has {page_count} pages, over the {MAX_SHELF_UPLOAD_PAGES}-page limit.",
        )
    return dest_path, page_count, form, filename


def _read_range(path: str, start: int, end: int):
    length = end - start + 1

    def gen():
        with open(path, "rb") as f:
            f.seek(start)
            remaining = length
            while remaining > 0:
                chunk = f.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    return gen()


async def get_book_file(request: Request):
    """
    Serves the raw PDF bytes for the mini app's pdf.js reader, with HTTP
    Range support -- pdf.js fetches a book page-by-page/byte-range-by-
    byte-range rather than downloading the whole file up front, which
    matters a lot for a 1500-page, 200MB book.
    """
    user = require_user(request)
    book_id = request.path_params["book_id"]
    book = _readable_or_403(user["id"], book_id)
    path = book["pdf_path"]
    await asyncio.to_thread(book_store.ensure_local, path)  # back from the bucket if it was evicted
    if not os.path.exists(path):
        raise ApiError(status_code=404, detail="The book file is missing on the server.")

    file_size = os.path.getsize(path)
    range_header = request.headers.get("range")

    if range_header is None:
        return StreamingResponse(
            _read_range(path, 0, file_size - 1),
            media_type="application/pdf",
            headers={"Content-Length": str(file_size), "Accept-Ranges": "bytes"},
        )

    try:
        _units, _, rng = range_header.partition("=")
        start_s, _, end_s = rng.partition("-")
        if not start_s:  # suffix range: the last N bytes
            start = max(0, file_size - int(end_s))
            end = file_size - 1
        else:
            start = int(start_s)
            end = int(end_s) if end_s else file_size - 1
        end = min(end, file_size - 1)
    except ValueError:
        raise ApiError(status_code=416, detail="Invalid Range header.")

    if start > end or start >= file_size:
        raise ApiError(status_code=416, detail="Requested range not satisfiable.")

    return StreamingResponse(
        _read_range(path, start, end),
        status_code=206,
        media_type="application/pdf",
        headers={
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Content-Length": str(end - start + 1),
            "Accept-Ranges": "bytes",
        },
    )


# ---------------------------------------------------------------------------
# Jobs (generic polling endpoint)
# ---------------------------------------------------------------------------

async def get_job_status(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    job_type = request.path_params["job_type"]
    _book_or_404(user["id"], book_id)  # 404 rather than leaking job state for someone else's book_id
    job = get_job(book_id, job_type)
    if job is None:
        return JSONResponse({"status": "none"})
    return JSONResponse(job)


# The work a user can leave and come back to (not indexing, which has its own badges).
_USER_JOB_PREFIXES = ("summary:", "quiz", "flashcards", "chapters", "send_chapters", "case")


def _cancellable(job: dict, user_id: int) -> bool:
    """A user's own running work, and preparing their own book for questions (a specialty book's index is everyone's)."""
    kind = str(job.get("type", ""))
    if job.get("status") != "running" or job.get("user_id") != user_id:
        return False
    return kind.startswith(_USER_JOB_PREFIXES) or (kind == "index" and not shared_library.is_shared_id(job["book_id"]))


async def cancel_job(request: Request):
    """
    Stop a running job of the user's. It is over for them at once; the worker behind it stops before its next step
    (job_cancel.py), and keeps its place among the user's running AI actions until then, so starting and cancelling
    over and over can't run more at once than MAX_PARALLEL_ACTIONS. What the finished part cost stays charged.
    """
    user = require_user(request)
    book_id = request.path_params["book_id"]
    job_type = request.path_params["job_type"]
    book = _book_or_404(user["id"], book_id)
    job = get_job(book_id, job_type)
    if job is None or not _cancellable(job, user["id"]):
        return JSONResponse({"cancelled": False, "status": (job or {}).get("status", "none")})
    key = _job_key(book_id, job_type)
    flag = _cancel_flags.get(key)
    if flag is not None:
        flag.set()
        _stopping.add(key)
    _jobs[key] = {
        "status": "cancelled", "result": None, "error": None, "progress": None, "finished_at": time.time(),
        "user_id": job["user_id"], "book_id": book_id, "type": job_type,
    }
    if job_type == "chapters":  # as it was before: divided (a Re-divide keeps the old chapters until the new ones), or not
        library.reset_chapters_status(user["id"], book_id, "done" if book.get("chapters") else "none")
    logger.info("Job %s cancelled by the user", key)
    return JSONResponse({"cancelled": True, "status": "cancelled"})


async def list_user_jobs(request: Request):
    """
    This user's running jobs and those finished in the last hour (no results), newest first. For one book
    (?book_id=), also its preparation for questions while that runs: the book page's "In progress" list.
    """
    user = require_user(request)
    _prune_jobs()
    book_id = request.query_params.get("book_id")
    out = []
    for job in list(_jobs.values()):
        if job.get("user_id") != user["id"] or job.get("status") == "cancelled":
            continue
        preparing = bool(book_id) and job.get("type") == "index" and job.get("status") == "running"
        if not preparing and not str(job.get("type", "")).startswith(_USER_JOB_PREFIXES):
            continue
        if book_id and job.get("book_id") != book_id:
            continue
        try:
            title = _book_or_404(user["id"], job["book_id"]).get("title")
        except ApiError:
            continue  # the book was deleted since
        out.append({
            "book_id": job["book_id"], "type": job["type"], "status": job["status"], "progress": job.get("progress"),
            "error": job.get("error"), "started_at": job.get("started_at"), "finished_at": job.get("finished_at"),
            "title": title, "can_cancel": _cancellable(job, user["id"]),
        })
    out.sort(key=lambda j: -(j.get("finished_at") or j.get("started_at") or 0))
    return JSONResponse({"jobs": out})


# ---------------------------------------------------------------------------
# 1. Divide into chapters
# ---------------------------------------------------------------------------

async def _run_chapter_division(user_id: int, book_id: str, pdf_path: str):
    def progress(done, total):
        # Called from inside asyncio.to_thread's worker thread. Plain dict
        # item assignment is atomic under the GIL, so writing straight into
        # _jobs here (rather than round-tripping through the event loop) is
        # safe -- unlike bot.py's chat-upload flow, nothing here needs to
        # touch the Telegram API or any other coroutine-only object.
        set_job_progress(book_id, "chapters", f"Reading page {done}/{total}...")

    page_count = await asyncio.to_thread(open_check, pdf_path)
    if page_count > MAX_BOOK_PAGES:
        raise ChapterDetectionError(f"This book has {page_count} pages, over the {MAX_BOOK_PAGES}-page limit.")
    chapters = await asyncio.to_thread(detect_chapters_cached, pdf_path, progress)
    ranges = compute_chapter_ranges(chapters, page_count)
    job_cancel.check()
    library.set_chapters(user_id, book_id, ranges)
    # A specialty book divided by one user is divided for everyone after.
    if shared_library.is_shared_id(book_id):
        shared = shared_library.get_book(book_id)
        if shared is not None and not shared.get("chapters"):
            shared_library.set_chapters(book_id, ranges)
    return ranges


async def divide_into_chapters(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    book = _book_or_404(user["id"], book_id)

    async def job():
        library.set_chapters_pending(user["id"], book_id)
        try:
            return await asyncio.wait_for(
                _run_chapter_division(user["id"], book_id, book["pdf_path"]),
                timeout=scaled_timeout(CHAPTER_DIVISION_TIMEOUT_SECONDS, book.get("page_count") or 0),
            )
        except asyncio.TimeoutError:
            library.set_chapters_error(user["id"], book_id, "Chapter detection took too long and timed out.")
            raise
        except ChapterDetectionError as e:
            library.set_chapters_error(user["id"], book_id, str(e))
            raise
        except Exception:
            library.set_chapters_error(user["id"], book_id, "Something went wrong dividing this book. Please try again.")
            raise

    # Metered: this is a full AI pass over up to 1,000 pages, and before it
    # counted against nothing, so delete-and-re-divide was unlimited.
    started = start_metered_job(book_id, "chapters", job(), user["id"], "books")
    return JSONResponse({"started": started})


async def send_chapter_files(request: Request):
    """
    Physically splits the book into one PDF per chapter (pdf_processor's
    split_pdf_by_chapters -- the same function bot.py's chat-upload flow
    uses) and sends each one as a Telegram document straight to the user's
    chat, exactly like a chat-based PDF upload does. The Book Shelf mini
    app itself only ever kept chapter BOUNDARIES (library.set_chapters),
    never split files, since the in-app reader/summarize/quiz features all
    work fine against page ranges of the original PDF -- this endpoint is
    the one place a mini-app user gets actual standalone per-chapter files
    to keep or share, by asking for them explicitly.

    Runs as a background job (like every other multi-minute mini-app
    action) since splitting a long book AND sending many documents one at
    a time (flood-control pacing included) can take a while.
    """
    user = require_user(request)
    book_id = request.path_params["book_id"]
    book = _readable_or_403(user["id"], book_id)
    chapters = book.get("chapters") or []
    if not chapters:
        raise ApiError(status_code=409, detail="Divide this book into chapters first.")

    async def job():
        output_dir = os.path.join(user_dir(user["id"]), "shelf_chapter_sends", book_id)
        shutil.rmtree(output_dir, ignore_errors=True)
        try:
            try:
                output_paths = await asyncio.to_thread(
                    split_pdf_by_chapters, book["pdf_path"], chapters, output_dir
                )
            except Exception:
                logger.exception("Splitting book %s into chapter files failed", book_id)
                raise RuntimeError("Couldn't split this book into chapter files. Please try again.")

            chat_id = _chat_id(user)
            if chat_id is None:
                raise RuntimeError("Chapter files are sent in Telegram: log in to the bot with this account first.")
            sent, total = await asyncio.wait_for(
                send_documents_by_chat_id(
                    tg_bot, chat_id, chapters, output_paths, get_reply_markup=build_chapter_ai_kb
                ),
                timeout=SEND_CHAPTER_FILES_TIMEOUT_SECONDS,
            )
            if sent == 0:
                raise RuntimeError(
                    "Couldn't send any chapter files to your chat -- make sure you've started a chat with the bot."
                )
            return {"sent": sent, "total": total}
        finally:
            # The files just delivered via Telegram serve no further purpose
            # sitting on disk -- clean them up the same way bot.py's own
            # chapter-send flow does, whether sending succeeded or not.
            shutil.rmtree(output_dir, ignore_errors=True)

    started = start_job(book_id, "send_chapters", job())
    return JSONResponse({"started": started})


# ---------------------------------------------------------------------------
# 2. Read -- the reader itself is client-side pdf.js against /file; no
#    separate endpoint needed.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 3. Summarize (whole book or one chapter)
# ---------------------------------------------------------------------------

async def summarize(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    book = _book_or_404(user["id"], book_id)
    chapters = book.get("chapters") or []

    body = await _json_body(request)

    scope = body.get("scope")
    if scope not in ("book", "chapter", "pages"):
        raise ApiError(status_code=400, detail="scope must be 'book', 'chapter' or 'pages'.")
    if scope != "pages" and not chapters:
        raise ApiError(status_code=409, detail="Divide this book into chapters first.")
    pages = int(book.get("page_count") or 0)
    if scope == "book" and pages > MAX_BOOK_SUMMARY_PAGES:
        raise ApiError(status_code=400, detail=f"Whole-book summaries are for books of up to {MAX_BOOK_SUMMARY_PAGES} pages, and "
                                               f"this one has {pages}. Summarize a chapter, or up to {MAX_PAGE_RANGE} pages at a time.")
    language = subscriptions.get_language(user["id"])

    if scope == "pages":
        # Any pages the user picks, chapters or not: summarized exactly like
        # one chapter (map-reduce over the whole range).
        start_page, end_page = _valid_page_range(body, book)
        label = f"Pages {start_page}–{end_page}" if end_page > start_page else f"Page {start_page}"

        async def job():
            title = f"{book['title']}, {label.lower()}"
            reuse_key = _reuse_key(book_id, "pages", title, start_page, end_page, language)
            saved = await _reuse_get("summary", reuse_key)
            if saved is not None:
                return saved
            try:
                text, hard_truncated = await asyncio.to_thread(
                    chapter_ai.extract_text_for_page_range,
                    book["pdf_path"],
                    start_page,
                    end_page,
                    chapter_ai.MAX_CHARS_HARD_CAP,
                )
                summary = await asyncio.wait_for(
                    asyncio.to_thread(chapter_ai.summarize_chapter_full, title, text, hard_truncated, language),
                    timeout=CHAPTER_SUMMARY_TIMEOUT_SECONDS,
                )
            except chapter_ai.ChapterAIError as e:
                raise RuntimeError(str(e).replace("this chapter", "these pages"))
            await _reuse_put("summary", reuse_key, summary)
            return summary

        job_type = f"summary:pages:{start_page}-{end_page}"
    elif scope == "chapter":
        chapter_index = body.get("chapter_index")
        if not isinstance(chapter_index, int) or isinstance(chapter_index, bool) or not (0 <= chapter_index < len(chapters)):
            raise ApiError(status_code=400, detail="Invalid chapter_index.")
        chapter = chapters[chapter_index]

        async def job():
            reuse_key = _reuse_key(
                book_id, "chapter", chapter["title"], chapter["start_page"], chapter["end_page"], language
            )
            saved = await _reuse_get("summary", reuse_key)
            if saved is not None:
                return saved
            try:
                # Extracted with MAX_CHARS_HARD_CAP (not the smaller
                # MAX_CHARS_PER_CHAPTER) and summarized via
                # summarize_chapter_full's map-reduce -- this is what makes a
                # long chapter's summary actually cover the WHOLE chapter
                # instead of only its first ~60,000 characters.
                text, hard_truncated = await asyncio.to_thread(
                    chapter_ai.extract_text_for_page_range,
                    book["pdf_path"],
                    chapter["start_page"],
                    chapter["end_page"],
                    chapter_ai.MAX_CHARS_HARD_CAP,
                )
                summary = await asyncio.wait_for(
                    asyncio.to_thread(
                        chapter_ai.summarize_chapter_full, chapter["title"], text, hard_truncated, language
                    ),
                    timeout=CHAPTER_SUMMARY_TIMEOUT_SECONDS,
                )
            except chapter_ai.ChapterAIError as e:
                raise RuntimeError(str(e))
            await _reuse_put("summary", reuse_key, summary)
            return summary

        job_type = f"summary:chapter:{chapter_index}"
    else:
        async def job():
            def progress(done, total):
                set_job_progress(book_id, "summary:book", f"Summarizing chapter {done}/{total}...")

            walked = chapters[:chapter_ai.MAX_CHAPTERS_FOR_WHOLE_BOOK_SUMMARY]
            reuse_key = _reuse_key(book_id, "book", book["title"], _chapter_spans(walked), language)
            saved = await _reuse_get("summary", reuse_key)
            if saved is not None:
                return saved
            skipped = []
            try:
                summary = await asyncio.wait_for(
                    asyncio.to_thread(
                        chapter_ai.summarize_whole_book,
                        book["title"],
                        book["pdf_path"],
                        chapters,
                        progress,
                        language,
                        time.monotonic() + BOOK_SUMMARY_TIMEOUT_SECONDS,
                        skipped,
                    ),
                    timeout=BOOK_SUMMARY_TIMEOUT_SECONDS,
                )
            except chapter_ai.ChapterAIError as e:
                raise RuntimeError(str(e))
            if not skipped:  # a summary that had to leave a chapter out is not kept for others
                await _reuse_put("summary", reuse_key, summary)
            return summary

        job_type = "summary:book"

    # A whole-book summary is one AI pass per chapter (often 30-80 calls),
    # so it costs one unit per chapter rather than one in total -- before,
    # it was the cheapest way to spend the most.
    units = min(len(chapters), chapter_ai.MAX_CHAPTERS_FOR_WHOLE_BOOK_SUMMARY) if scope == "book" else 1
    started = start_metered_job(book_id, job_type, job(), user["id"], "summaries", units)
    return JSONResponse({"started": started, "job_type": job_type})


async def export_summary_pdf(request: Request):
    """
    Renders an already-generated summary (whole-book or single-chapter) as
    a PDF and sends it as a Telegram document to the user's own chat with
    the bot, for the "📄 Export as PDF" button under the summary in the
    mini app's Summarize panel. Same reasoning and pattern as
    export_answer_pdf (Ask AI's own PDF export): the frontend already has
    the exact summary text on screen, and Telegram's in-app WebView has no
    reliable way to save a browser-triggered download, so the bot delivers
    it instead.
    """
    user = require_user(request)
    book_id = request.path_params["book_id"]
    book = _book_or_404(user["id"], book_id)

    body = await _json_body(request)

    text = _text(body, "text", 400000)
    title = _text(body, "title", 300) or book.get("title") or "Summary"
    if not text:
        raise ApiError(status_code=400, detail="Nothing to export -- generate a summary first.")

    try:
        pdf_bytes = await asyncio.to_thread(pdf_export.generate_text_pdf, title, text)
    except Exception:
        logger.exception("Summary PDF export failed for book_id=%s", book_id)
        raise ApiError(status_code=500, detail="Couldn't build the PDF. Please try again.")

    filename = safe_pdf_filename(f"{title} - Summary")
    return await _deliver_file(request, user, pdf_bytes, filename, f"📝 Summary -- {title}")


# ---------------------------------------------------------------------------
# 4. Ask questions using AI (reuses the pdf_qa module built for /ask in chat)
# ---------------------------------------------------------------------------

def _async_progress(sync_progress):
    async def _cb(text):
        sync_progress(text)
    return _cb


async def index_book(request: Request):
    """Kicks off Q&A indexing (Voyage embeddings) for this book, as a background job."""
    user = require_user(request)
    book_id = request.path_params["book_id"]
    book = _book_or_404(user["id"], book_id)

    if library.is_shared_ref(book):
        # A specialty book's index is the library's, built once for everyone.
        # Never rebuild it per user; report its state through the same job
        # entry the client polls.
        if book.get("qa_indexed"):
            _jobs[_job_key(book_id, "index")] = {
                "status": "done", "result": {"num_chunks": book.get("num_chunks", 0)}, "error": None, "progress": None,
            }
            return JSONResponse({"started": True})
        if (get_job(book_id, "index") or {}).get("status") == "running":
            return JSONResponse({"started": True})
        if not (has_full_access(user["id"]) or subscriptions.is_admin(user["id"])):
            raise ApiError(status_code=402, detail="This book is still being prepared. Please try again later.")
        shared = shared_library.get_book(book_id) or {}
        if shared.get("index_error") and not subscriptions.is_admin(user["id"]):
            # A failed full-book indexing run is the admin's to retry; any
            # user re-triggering it was an unmetered, repeatable cost.
            raise ApiError(status_code=409, detail="This book is still being prepared by the admin. Please try again later.")
        return JSONResponse({"started": _start_shared_index(book_id)})

    # Indexing one's own book costs embeddings: a plan with credits left (or the admin), one running action
    if not (has_full_access(user["id"]) or subscriptions.is_admin(user["id"])):
        raise ApiError(status_code=402, detail="Preparing a book for questions needs a plan.", limit="plan")
    try:
        subscriptions.require_credits(user["id"])
        subscriptions.begin_action(user["id"])
    except subscriptions.TooManyAtOnce as e:
        raise ApiError(status_code=429, detail=str(e))
    except subscriptions.QuotaExceeded as e:
        raise ApiError(status_code=402, detail=str(e))

    async def job():
        def progress(text):
            set_job_progress(book_id, "index", text)

        try:
            return await _index_job(progress)
        finally:
            subscriptions.end_action(user["id"])

    async def _index_job(progress):
        try:
            num_chunks = await asyncio.wait_for(
                pdf_qa.build_index(book["pdf_path"], book_id, book["title"], progress_cb=_async_progress(progress)),
                timeout=scaled_timeout(QA_INDEXING_TIMEOUT_SECONDS, book.get("page_count") or 0),
            )
        except pdf_qa.IndexingError as e:
            raise RuntimeError(str(e))
        job_cancel.check()
        library.mark_indexed(user["id"], book_id, num_chunks)
        return {"num_chunks": num_chunks}

    coro = job()
    try:
        started = start_job(book_id, "index", coro)
    except BaseException:
        coro.close()
        subscriptions.end_action(user["id"])
        raise
    if not started:
        coro.close()
        subscriptions.end_action(user["id"])
    return JSONResponse({"started": started})


async def ask_book(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    book = _book_or_404(user["id"], book_id)

    body = await _json_body(request)
    question = _text(body, "question", 4000)
    raw_history = body.get("history") or []
    raw_session_id = body.get("session_id")
    session_id = raw_session_id.strip() if isinstance(raw_session_id, str) and raw_session_id.strip() else None
    mode = body.get("mode") if body.get("mode") in ("single", "conversational") else "single"

    if not book.get("qa_indexed"):
        raise ApiError(status_code=409, detail="Index this book for Q&A first (tap 'Ask questions using AI').")
    if not question:
        raise ApiError(status_code=400, detail="Question can't be empty.")

    # history is only ever client-supplied conversation state for THIS
    # book/session (see app.js's "Conversational" mode) -- validated
    # defensively since it's untrusted input, same as any other body field.
    if not isinstance(raw_history, list):
        raise ApiError(status_code=400, detail="Invalid history.")
    history = []
    for turn in raw_history[-pdf_qa.MAX_HISTORY_TURNS:]:
        if not isinstance(turn, dict):
            raise ApiError(status_code=400, detail="Invalid history entry.")
        q, a = turn.get("question"), turn.get("answer")
        if not isinstance(q, str) or not isinstance(a, str):
            raise ApiError(status_code=400, detail="Invalid history entry.")
        history.append({"question": q[:_HISTORY_Q_CHARS], "answer": a[:_HISTORY_A_CHARS]})

    # Consumed only once the request is known to be valid, and refunded by
    # the metered block on any failure below -- a timeout or an AI error
    # used to cost the user one of their ten daily questions.
    try:
        with subscriptions.metered(user["id"], "questions"):
            result = await asyncio.wait_for(
                pdf_qa.answer_question(
                    book_id, question, history=history, language=subscriptions.get_language(user["id"]),
                    title=book["title"],
                ),
                timeout=ASK_TIMEOUT_SECONDS,
            )
    except subscriptions.QuotaExceeded as e:
        raise ApiError(status_code=402, detail=str(e))
    except asyncio.TimeoutError:
        raise ApiError(status_code=504, detail="That took too long and wasn't counted. Please try again.")
    except pdf_qa.IndexingError as e:
        # pdf_qa's own messages are written for users (not indexed yet,
        # search service down); the metered block has already refunded.
        raise ApiError(status_code=409, detail=f"{e} (Not counted.)")
    except ApiError:
        raise
    except Exception:
        logger.exception("Book Q&A failed for book_id=%s", book_id)
        raise ApiError(status_code=500, detail="Something went wrong answering that (not counted). Please try again.")

    # session_id is a client-generated thread id (see app.js's genId()) --
    # every question asked in the same Ask AI thread carries the same one,
    # so the whole conversation lands in one history entry for "🕘 History"
    # to reopen later, not just this single exchange. Persistence failing
    # should never take down an otherwise-successful answer, so it's
    # best-effort and logged rather than raised.
    if session_id:
        try:
            library.append_qa_turn(
                user["id"], book_id, session_id, mode, question, result["answer"], result.get("sources", [])
            )
        except Exception:
            logger.exception("Failed to persist Q&A turn to history for book_id=%s", book_id)

    return JSONResponse(result)


async def list_qa_sessions_endpoint(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    _book_or_404(user["id"], book_id)
    return JSONResponse({"sessions": library.list_qa_sessions(user["id"], book_id)})


async def get_qa_session_endpoint(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    _book_or_404(user["id"], book_id)
    session_id = request.path_params["session_id"]
    session = library.get_qa_session(user["id"], book_id, session_id)
    if session is None:
        raise ApiError(status_code=404, detail="Conversation not found.")
    return JSONResponse(session)


async def export_answer_pdf(request: Request):
    """
    Renders one already-answered Q&A exchange (question + Claude's answer +
    its numbered sources) as a PDF and sends it as a Telegram document to
    the user's own chat with the bot, for the "Export as PDF" button under
    each answer in the mini app's Ask AI panel.

    Sent via Telegram rather than streamed back as an HTTP response: this
    runs inside Telegram's in-app WebView, which has no native "save file"
    UI, and the standard web trick (an object URL + hidden <a download>)
    doesn't reliably save anything a user can find afterwards there --
    confirmed broken in practice. Every user of this mini app already has
    an open chat with this exact bot (that's how they got here), so
    delivering the file where Telegram itself already knows how to offer a
    download is the reliable option, same reasoning as bot.py's own
    chapter-file/drug-lookup PDF exports.

    Deliberately takes the question/answer/sources straight from the
    request body instead of re-running pdf_qa.answer_question() -- the
    frontend already has the exact exchange the user is looking at (see
    app.js's qaHistory), and re-asking would cost another Claude call, risk
    a slightly different answer, and require re-sending conversation
    history just to reconstruct something already in hand. Same
    "deliberately dumb formatting step" philosophy as pdf_export.py's other
    caller (drug_lookup's "Export as PDF").
    """
    user = require_user(request)
    book_id = request.path_params["book_id"]
    book = _book_or_404(user["id"], book_id)

    body = await _json_body(request)

    question = _text(body, "question", 4000)
    answer = _text(body, "answer", 20000)
    raw_sources = body.get("sources") or []

    if not question or not answer:
        raise ApiError(status_code=400, detail="Nothing to export -- question and answer are both required.")
    if not isinstance(raw_sources, list):
        raise ApiError(status_code=400, detail="Invalid sources.")

    sources = []
    for s in raw_sources:
        if not isinstance(s, dict):
            continue
        n, page, text = s.get("n"), s.get("page"), s.get("text")
        if isinstance(n, int) and isinstance(page, int) and isinstance(text, str):
            sources.append({"n": n, "page": page, "text": text})

    body_lines = [
        "Q: " + question,
        "",
        answer,
    ]
    if sources:
        body_lines.append("")
        body_lines.append("Sources")
        for s in sources:
            body_lines.append(f"[{s['n']}] Page {s['page']} — {s['text']}")

    try:
        pdf_bytes = await asyncio.to_thread(
            pdf_export.generate_text_pdf, book.get("title") or "Book Q&A", "\n".join(body_lines)
        )
    except Exception:
        logger.exception("Q&A answer PDF export failed for book_id=%s", book_id)
        raise ApiError(status_code=500, detail="Couldn't build the PDF. Please try again.")

    filename = safe_pdf_filename((book.get("title") or "qa-answer") + " - Q&A")
    return await _deliver_file(request, user, pdf_bytes, filename, f"📄 Q&A export -- {book.get('title') or 'your book'}")


# ---------------------------------------------------------------------------
# 5. Quiz (chapter selection, difficulty, question count)
# ---------------------------------------------------------------------------

async def create_quiz(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    book = _book_or_404(user["id"], book_id)
    chapters = book.get("chapters") or []
    if not chapters:
        raise ApiError(status_code=409, detail="Divide this book into chapters first.")

    body = await _json_body(request)

    chapter_indices = body.get("chapter_indices")
    difficulty = body.get("difficulty")
    num_questions = body.get("num_questions")

    chapter_indices = _valid_chapter_indices(chapter_indices, chapters)
    selected = [chapters[i] for i in chapter_indices]
    # Validated here, before any allowance is taken, rather than only inside
    # the job where a bad value surfaced as a failed (and charged) quiz.
    if difficulty not in quiz_ai.VALID_DIFFICULTIES:
        raise ApiError(status_code=400, detail="Pick a difficulty: easy, medium or difficult.")
    if not isinstance(num_questions, int) or isinstance(num_questions, bool) or not (1 <= num_questions <= quiz_ai.MAX_QUESTIONS):
        raise ApiError(status_code=400, detail=f"Number of questions must be between 1 and {quiz_ai.MAX_QUESTIONS}.")

    language = subscriptions.get_language(user["id"])

    async def job():
        # Library books: a quiz made for one student is offered to others
        # who ask for the same chapters, level and length. Nobody is given
        # a quiz twice; once a student has had every saved one, a new one
        # is written (and saved for the next student).
        reuse_key = _reuse_key(book_id, book["title"], _chapter_spans(selected), difficulty, num_questions, language)
        if reuse_key is not None:
            saved = await asyncio.to_thread(ai_reuse.pool_take, "quiz", reuse_key, user["id"])
            if saved is not None:
                return saved
        try:
            questions = await asyncio.wait_for(
                asyncio.to_thread(
                    quiz_ai.generate_quiz,
                    book["title"],
                    book["pdf_path"],
                    selected,
                    difficulty,
                    num_questions,
                    language,
                ),
                timeout=QUIZ_GENERATION_TIMEOUT_SECONDS,
            )
        except quiz_ai.QuizError as e:
            raise RuntimeError(str(e))
        job_cancel.check()
        if reuse_key is not None and len(questions) == num_questions:  # only complete quizzes are kept
            await asyncio.to_thread(ai_reuse.pool_add, "quiz", reuse_key, questions, user["id"], _QUIZ_POOL_SIZE)
        return questions

    started = start_metered_job(book_id, "quiz", job(), user["id"], "quizzes")
    return JSONResponse({"started": started})


# ---------------------------------------------------------------------------
# Clinical case practice (beta) -- case_practice.py
# ---------------------------------------------------------------------------

CASE_AI_TIMEOUT_SECONDS = 120


async def create_case(request: Request):
    """
    Builds a patient case from one chapter (a job: it takes 10-30 s, or no
    time when a pooled case from a library book is reused). Counts as one of
    the plan's daily cases (config.TIERS daily_cases).
    """
    user = require_user(request)
    book_id = request.path_params["book_id"]
    book = _book_or_404(user["id"], book_id)
    chapters = book.get("chapters") or []
    if not chapters:
        raise ApiError(status_code=409, detail="Divide this book into chapters first.")
    body = await _json_body(request)
    index = _valid_chapter_indices([body.get("chapter_index")], chapters)[0]
    level = body.get("level")
    if level not in case_practice.LEVELS:
        raise ApiError(status_code=400, detail="Pick a level.")

    async def job():
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(
                    case_practice.create, user["id"], book_id, book["title"], book["pdf_path"], chapters[index], level,
                    subscriptions.get_language(user["id"]), shared_library.is_shared_id(book_id),
                ),
                timeout=CASE_AI_TIMEOUT_SECONDS,
            )
        except case_practice.CaseError as e:
            raise RuntimeError(str(e))

    started = start_metered_job(book_id, "case", job(), user["id"], "cases")
    return JSONResponse({"started": started})


async def list_cases(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    _book_or_404(user["id"], book_id)
    return JSONResponse({"cases": case_practice.list_cases(user["id"], book_id), "max_turns": case_practice.MAX_TURNS})


def _case_or_404(user_id: int, case_id: str) -> dict:
    case = case_practice.load(user_id, case_id)
    if case is None:
        raise ApiError(status_code=404, detail="This case is no longer available.")
    return case


_case_busy: set = set()  # (user, case) with an AI call in flight: one turn at a time


async def _case_call(user_id: int, case_id: str, fn, *args):
    key = (user_id, case_id)
    if key in _case_busy:
        raise ApiError(status_code=409, detail="Still answering your last message.")
    try:
        subscriptions.require_credits(user_id)  # a case already started still stops when the credits run out
    except subscriptions.QuotaExceeded as e:
        raise ApiError(status_code=402, detail=str(e))
    case_book = (case_practice.load(user_id, case_id) or {}).get("book_id") or ""
    if shared_library.is_shared_id(case_book):
        _require_library(user_id, case_book)
    if not (has_full_access(user_id) or subscriptions.is_admin(user_id)):
        # Without a plan (a guest, or a plan that ended): only today's free cases go on, not the ones started while a
        # plan ran (each up to MAX_TURNS AI turns)
        case = case_practice.load(user_id, case_id) or {}
        if time.strftime("%Y-%m-%d", time.gmtime(case.get("created_at") or 0)) != time.strftime("%Y-%m-%d", time.gmtime()):
            raise ApiError(status_code=402, detail="Continuing this case needs a plan. Renew it in the sales bot, "
                                                   "or start one of today's free cases.", limit="plan")
    _case_busy.add(key)
    try:
        return await asyncio.wait_for(asyncio.to_thread(fn, user_id, *args), timeout=CASE_AI_TIMEOUT_SECONDS)
    except case_practice.CaseError as e:
        raise ApiError(status_code=400, detail=str(e))
    except asyncio.TimeoutError:
        raise ApiError(status_code=504, detail="The AI took too long. Please try again.")
    finally:
        _case_busy.discard(key)


async def get_case(request: Request):
    user = require_user(request)
    return JSONResponse(case_practice.public(_case_or_404(user["id"], request.path_params["case_id"])))


async def case_export(request: Request):
    """The case (consultation, and once finished the feedback) as a PDF, sent to the user's Telegram chat."""
    user = require_user(request)
    case = _case_or_404(user["id"], request.path_params["case_id"])
    p = case["hidden"]["patient"]
    title = f"Patient case: {p.get('name')}, {p.get('age')} ({case['chapter_title']})"
    try:
        pdf_bytes = await asyncio.to_thread(
            pdf_export.generate_text_pdf, title, case_practice.report_text(case, case.get("book_title") or "")
        )
    except Exception:
        logger.exception("Case PDF export failed")
        raise ApiError(status_code=500, detail="Couldn't build the PDF. Please try again.")
    return await _deliver_file(request, user, pdf_bytes, safe_pdf_filename(title), f"🩺 {title}")


async def case_message(request: Request):
    user = require_user(request)
    case = _case_or_404(user["id"], request.path_params["case_id"])
    body = await _json_body(request)
    text = body.get("text")
    if not isinstance(text, str):
        raise ApiError(status_code=400, detail="Type a question, an examination or a test.")
    return JSONResponse(await _case_call(user["id"], case["id"], case_practice.reply, case, text))


def _voice_case(request: Request) -> tuple[dict, dict]:
    """🎙 Voice is a private trial: the admin's own cases, in English (case_voice.py)."""
    user = require_user(request)
    if not subscriptions.is_admin(user["id"]):
        raise ApiError(status_code=403, detail="Voice isn't available yet.")
    _panel_lock_check(user)
    case = _case_or_404(user["id"], request.path_params["case_id"])
    if (case.get("language") or "English") != "English":
        raise ApiError(status_code=400, detail="Voice works in English cases only.")
    if case.get("feedback"):
        raise ApiError(status_code=400, detail="This case is finished.")
    return user, case


async def _voice_call(fn, *args):
    try:
        return await asyncio.to_thread(fn, *args)
    except case_voice.VoiceError as e:
        raise ApiError(status_code=400, detail=str(e))


async def case_hear(request: Request):
    """A recording (WAV) -> {text}: what the student said, for them to check before it is sent."""
    user, case = _voice_case(request)
    sound = bytearray()
    async for chunk in request.stream():
        sound += chunk
        if len(sound) > case_voice.MAX_AUDIO_BYTES:
            raise ApiError(status_code=413, detail=f"Keep each recording under {case_voice.MAX_SECONDS} seconds.")
    text = await _voice_call(case_voice.listen, user["id"], case["id"], bytes(sound))
    return JSONResponse({"text": text[:case_practice.MAX_MESSAGE_CHARS]}, headers={"X-Voice-Cost": str(case_voice.cost(case["id"]))})


async def case_say(request: Request):
    """The patient's opening words (0) or message n-1 as MP3."""
    user, case = _voice_case(request)
    sound = await _voice_call(case_voice.speak, user["id"], case, request.path_params["index"])
    return Response(sound, media_type="audio/mpeg",
                    headers={"Cache-Control": "no-store", "X-Voice-Cost": str(case_voice.cost(case["id"]))})


async def case_finish(request: Request):
    user = require_user(request)
    case = _case_or_404(user["id"], request.path_params["case_id"])
    body = await _json_body(request)
    diagnosis, plan = body.get("diagnosis") or "", body.get("plan") or ""
    if not isinstance(diagnosis, str) or not isinstance(plan, str):
        raise ApiError(status_code=400, detail="Invalid answer.")
    return JSONResponse(await _case_call(user["id"], case["id"], case_practice.assess, case, diagnosis, plan))


async def delete_case(request: Request):
    user = require_user(request)
    case = _case_or_404(user["id"], request.path_params["case_id"])
    try:
        os.remove(case_practice._path(user["id"], case["id"]))
    except OSError:
        pass
    return JSONResponse({"ok": True})


# ---------------------------------------------------------------------------
# Clinical calculators -- calculators.py. Pure arithmetic: free, no allowance.
# ---------------------------------------------------------------------------

async def calc_catalog(request: Request):
    require_user(request)
    return JSONResponse({"categories": calculators.CATEGORIES, "calculators": calculators.catalog()})


async def calc_compute(request: Request):
    require_user(request)
    body = await _json_body(request)
    try:
        return JSONResponse(calculators.compute(request.path_params["calc_id"], body.get("values")))
    except KeyError:
        raise ApiError(status_code=404, detail="Unknown calculator.")
    except calculators.CalcError as e:
        raise ApiError(status_code=400, detail=str(e))


async def save_quiz_attempt_endpoint(request: Request):
    """
    Records one finished (or ended-early) quiz attempt for "🕘 Quiz History"
    to list and reopen later, called when the user taps "🏁 End Test".

    The score is computed HERE from `questions` + `answers`, never trusted
    from the client, even though this is a personal study history with no
    competitive stakes -- it's just as easy to get right server-side, and
    it means a frontend bug can never silently write a wrong score into a
    student's own history.
    """
    user = require_user(request)
    book_id = request.path_params["book_id"]
    book = _book_or_404(user["id"], book_id)

    body = await _json_body(request)

    questions = body.get("questions")
    answers = body.get("answers")
    difficulty = body.get("difficulty")
    chapter_titles = body.get("chapter_titles")

    if not isinstance(questions, list) or not questions:
        raise ApiError(status_code=400, detail="No questions to record.")
    if len(questions) > quiz_ai.MAX_QUESTIONS:
        raise ApiError(status_code=400, detail="Too many questions.")
    if not isinstance(answers, list) or len(answers) != len(questions):
        raise ApiError(status_code=400, detail="answers must be a list the same length as questions.")
    if not isinstance(chapter_titles, list):
        chapter_titles = []
    if difficulty not in quiz_ai.VALID_DIFFICULTIES:
        difficulty = "medium"

    validated_questions = []
    correct_count = 0
    for q, a in zip(questions, answers):
        if not isinstance(q, dict) or "question" not in q or "options" not in q or "correct_index" not in q:
            raise ApiError(status_code=400, detail="Malformed question entry.")
        options = q["options"]
        if not isinstance(options, list) or len(options) != 4:
            raise ApiError(status_code=400, detail="Question does not have exactly 4 options.")
        ci = q["correct_index"]
        if isinstance(ci, bool) or not isinstance(ci, int) or not (0 <= ci < 4):
            raise ApiError(status_code=400, detail="Invalid correct_index in question.")
        # a is the user's chosen option index for this question, or null/None
        # if they never answered it before ending the test early.
        chosen = a if (isinstance(a, int) and not isinstance(a, bool) and 0 <= a < 4) else None
        if chosen is not None and chosen == ci:
            correct_count += 1
        validated_questions.append(
            {
                "question": str(q["question"])[:2000],
                "options": [str(o)[:600] for o in options],
                "correct_index": ci,
                "explanation": str(q.get("explanation", ""))[:3000],
            }
        )

    total = len(validated_questions)
    attempt = {
        "attempt_id": uuid.uuid4().hex[:12],
        "created_at": time.time(),
        "difficulty": difficulty,
        "chapter_titles": [str(t)[:200] for t in chapter_titles][:50],
        "questions": validated_questions,
        "answers": [a if (isinstance(a, int) and not isinstance(a, bool) and 0 <= a < 4) else None for a in answers],
        "correct_count": correct_count,
        "total": total,
        "percentage": round(100 * correct_count / total, 1) if total else 0,
    }
    library.save_quiz_attempt(user["id"], book_id, attempt)
    return JSONResponse(attempt)


async def list_quiz_attempts_endpoint(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    _book_or_404(user["id"], book_id)
    return JSONResponse({"attempts": library.list_quiz_attempts(user["id"], book_id)})


async def get_quiz_attempt_endpoint(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    _book_or_404(user["id"], book_id)
    attempt_id = request.path_params["attempt_id"]
    attempt = library.get_quiz_attempt(user["id"], book_id, attempt_id)
    if attempt is None:
        raise ApiError(status_code=404, detail="Quiz attempt not found.")
    return JSONResponse(attempt)


# ---------------------------------------------------------------------------
# 6. Flashcards -- the mini app's own Flashcards section per book, sharing
# the exact same flashcards.py-backed deck flashcard_flow.py's chat-side
# 🧠 Study Tools -> 🗂 Flashcards uses, so cards generated/reviewed in
# either place show up in both.
# ---------------------------------------------------------------------------

def _flashcard_deck_summary(user_id: int, book_id: str) -> dict:
    return {
        "cards": flashcards.get_deck(user_id, book_id),
        "due_count": flashcards.count_due(user_id, book_id),
        "all_count": flashcards.count_all(user_id, book_id),
        "hard_count": flashcards.count_hard(user_id, book_id),
    }


async def list_flashcards_endpoint(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    _book_or_404(user["id"], book_id)
    return JSONResponse(_flashcard_deck_summary(user["id"], book_id))


async def generate_flashcards_endpoint(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    book = _book_or_404(user["id"], book_id)
    chapters = book.get("chapters") or []
    body = await _json_body(request)
    num_cards = body.get("num_cards")

    page_range = None
    if body.get("start_page") is not None or body.get("end_page") is not None:
        # From pages the user picks: one "chapter" made of exactly those pages.
        start_page, end_page = _valid_page_range(body, book)
        page_range = [start_page, end_page]
        label = f"Pages {start_page}–{end_page}" if end_page > start_page else f"Page {start_page}"
        selected = [{"title": label, "start_page": start_page, "end_page": end_page}]
        chapter_indices = _chapters_in_range(chapters, start_page, end_page)
    else:
        if not chapters:
            raise ApiError(status_code=409, detail="Divide this book into chapters first.")
        chapter_indices = _valid_chapter_indices(body.get("chapter_indices"), chapters)
        selected = [chapters[i] for i in chapter_indices]
    if (
        not isinstance(num_cards, int)
        or isinstance(num_cards, bool)
        or not (1 <= num_cards <= chapter_ai.MAX_CARDS_PER_GENERATION)
    ):
        raise ApiError(status_code=400, detail=f"num_cards must be a whole number between 1 and {chapter_ai.MAX_CARDS_PER_GENERATION}.")

    # Cards already generated from any of these same chapters -- told to
    # Claude below as "already covered" so a second generation round for
    # the same chapter(s) writes genuinely new cards instead of repeats
    # (see chapter_ai.generate_flashcards's existing_fronts docstring).
    if page_range:
        existing_fronts = [c["front"] for c in flashcards.cards_for_pages(user["id"], book_id, *page_range)]
    else:
        existing_fronts = [c["front"] for c in flashcards.cards_for_chapters(user["id"], book_id, chapter_indices)]

    language = subscriptions.get_language(user["id"])

    async def job():
        # Library books: a student's FIRST set from a selection is the same
        # request for everyone, so it is made once and reused. A student who
        # already has cards from these pages gets new ones written around
        # them, as before.
        reuse_key = None if existing_fronts else _reuse_key(
            book_id, book["title"], _chapter_spans(selected), num_cards, language
        )
        raw_cards = await _reuse_get("flashcards", reuse_key)
        if raw_cards is None:
            try:
                raw_cards = await asyncio.wait_for(
                    asyncio.to_thread(
                        chapter_ai.generate_flashcards_multi,
                        book["title"],
                        book["pdf_path"],
                        selected,
                        num_cards,
                        language,
                        existing_fronts=existing_fronts,
                    ),
                    timeout=FLASHCARD_GENERATION_TIMEOUT_SECONDS,
                )
            except chapter_ai.ChapterAIError as e:
                raise RuntimeError(str(e))
            if len(raw_cards) >= num_cards:  # only complete sets are kept
                await _reuse_put("flashcards", reuse_key, raw_cards)
        job_cancel.check()
        chapter_label = ", ".join(c["title"] for c in selected)[:200]
        added = flashcards.add_cards(user["id"], book_id, book["title"], chapter_label, chapter_indices, raw_cards,
                                     pages=page_range)
        return _flashcard_deck_summary(user["id"], book_id) | {"added_count": len(added)}

    started = start_metered_job(book_id, "flashcards", job(), user["id"], "flashcards")
    return JSONResponse({"started": started})


async def review_flashcard_endpoint(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    _book_or_404(user["id"], book_id)

    body = await _json_body(request)

    card_id = body.get("card_id")
    quality = body.get("quality")
    if not isinstance(card_id, str) or not card_id:
        raise ApiError(status_code=400, detail="card_id is required.")
    if not isinstance(quality, int) or isinstance(quality, bool) or not (0 <= quality <= 5):
        raise ApiError(status_code=400, detail="quality must be a whole number between 0 and 5.")

    card = flashcards.review_card(user["id"], book_id, card_id, quality)
    if card is None:
        raise ApiError(status_code=404, detail="Card not found.")
    return JSONResponse(card)


async def export_flashcards_pdf(request: Request):
    """The deck as a PDF (question, then answer, by chapter): to the Telegram chat, or downloaded on the website."""
    user = require_user(request)
    book_id = request.path_params["book_id"]
    book = _book_or_404(user["id"], book_id)
    cards = flashcards.get_deck(user["id"], book_id)
    if not cards:
        raise ApiError(status_code=409, detail="No cards to export yet -- generate some first.")
    lines, chapter = [], None
    for n, c in enumerate(cards, 1):
        ch = c.get("chapter_title") or ""
        if ch and ch != chapter:
            chapter = ch
            lines += ["", ch.upper(), ""]
        lines += [f"{n}. Q: {c.get('front', '')}", f"A: {c.get('back', '')}", ""]
    title = f"{book['title']} - Flashcards"
    try:
        pdf_bytes = await asyncio.to_thread(pdf_export.generate_text_pdf, title, "\n".join(lines).strip())
    except Exception:
        logger.exception("Flashcards PDF export failed")
        raise ApiError(status_code=500, detail="Couldn't build the PDF. Please try again.")
    return await _deliver_file(request, user, pdf_bytes, safe_pdf_filename(title), f"🗂 Flashcards -- {book['title']}")


async def export_quiz_attempt_pdf(request: Request):
    """One quiz attempt: questions, options, the right answer, what was chosen and the explanation."""
    user = require_user(request)
    book_id = request.path_params["book_id"]
    book = _book_or_404(user["id"], book_id)
    attempt = library.get_quiz_attempt(user["id"], book_id, request.path_params["attempt_id"])
    if attempt is None:
        raise ApiError(status_code=404, detail="Quiz attempt not found.")
    lines = [f"Score: {attempt.get('correct_count')} / {attempt.get('total')} ({attempt.get('percentage')}%)", ""]
    for qi, q in enumerate(attempt.get("questions") or []):
        answers = attempt.get("answers") or []
        chosen = answers[qi] if qi < len(answers) else None
        lines.append(f"{qi + 1}. {q.get('question', '')}")
        for oi, opt in enumerate(q.get("options") or []):
            mark = " (correct)" if oi == q.get("correct_index") else (" (your answer)" if oi == chosen else "")
            lines.append(f"   {'ABCDEFGH'[oi] if oi < 8 else oi + 1}. {opt}{mark}")
        if chosen is None:
            lines.append("   (left unanswered)")
        if q.get("explanation"):
            lines.append(f"Explanation: {q['explanation']}")
        lines.append("")
    title = f"{book['title']} - Quiz {attempt.get('percentage')}%"
    try:
        pdf_bytes = await asyncio.to_thread(pdf_export.generate_text_pdf, title, "\n".join(lines).strip())
    except Exception:
        logger.exception("Quiz PDF export failed")
        raise ApiError(status_code=500, detail="Couldn't build the PDF. Please try again.")
    return await _deliver_file(request, user, pdf_bytes, safe_pdf_filename(title), f"❓ Quiz -- {book['title']}")


async def export_flashcards_endpoint(request: Request):
    """
    Builds the deck's .apkg and sends it as a Telegram document to the
    user's own chat with the bot -- same reasoning as export_summary_pdf
    above: Telegram's in-app WebView has no reliable way to save a
    browser-triggered download, so the bot delivers it instead.
    """
    user = require_user(request)
    book_id = request.path_params["book_id"]
    book = _book_or_404(user["id"], book_id)

    cards = flashcards.get_deck(user["id"], book_id)
    if not cards:
        raise ApiError(status_code=409, detail="No cards to export yet -- generate some first.")

    workdir = user_dir(user["id"])
    # A file of its own per export: two taps used to share one path, and one
    # export's cleanup deleted the file the other was still reading.
    fd, output_path = tempfile.mkstemp(dir=workdir, prefix="anki-", suffix=".apkg")
    os.close(fd)
    try:
        await asyncio.to_thread(anki_export.export_deck_to_apkg, book["title"], book_id, cards, output_path)
        with open(output_path, "rb") as f:
            apkg_bytes = f.read()
    except anki_export.AnkiExportError as e:
        raise ApiError(status_code=500, detail=f"Couldn't export: {e}")
    finally:
        _safe_remove(output_path)

    filename = (re.sub(r"[^\w.\- ]", "_", book["title"][:50]).strip(". ") or "deck") + ".apkg"
    return await _deliver_file(request, user, apkg_bytes, filename, f"🗂 Anki deck -- {book['title']}")


async def delete_flashcards_endpoint(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    _book_or_404(user["id"], book_id)
    flashcards.delete_deck(user["id"], book_id)
    return JSONResponse({"deleted": True})


# ---------------------------------------------------------------------------
# 7. Notes -- the reader's own "📝 Notes" button per page, sharing the exact
# same notes.py-backed store as the chat-side 🧠 Study Tools -> 📓 My Notes,
# so a note added while reading shows up there too (and vice versa).
# ---------------------------------------------------------------------------

async def list_notes_endpoint(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    _book_or_404(user["id"], book_id)
    return JSONResponse({"notes": notes.list_notes(user["id"], book_id)})


async def add_note_endpoint(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    book = _book_or_404(user["id"], book_id)

    body = await _json_body(request)

    text = _text(body, "text", 10000)
    if not text:
        raise ApiError(status_code=400, detail="Note text is required.")

    page = body.get("page")
    if page is not None:
        if not isinstance(page, int) or isinstance(page, bool) or not (1 <= page <= book["page_count"]):
            raise ApiError(status_code=400, detail="Invalid page number.")

    note = notes.add_note(user["id"], book_id, page, text)
    return JSONResponse(note)


async def delete_note_endpoint(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    _book_or_404(user["id"], book_id)
    note_id = request.path_params["note_id"]
    deleted = notes.delete_note(user["id"], book_id, note_id)
    if not deleted:
        raise ApiError(status_code=404, detail="Note not found.")
    return JSONResponse({"deleted": True})


# ---------------------------------------------------------------------------
# 7b. Reader tools (reader_tools.py): highlights, search in the book, and
# what can be done with selected text (explain it, make flashcards of it).
# ---------------------------------------------------------------------------

def _page_param(body: dict, book: dict, required: bool = True):
    page = body.get("page")
    if page is None and not required:
        return None
    if not isinstance(page, int) or isinstance(page, bool) or not (1 <= page <= (book.get("page_count") or 10**6)):
        raise ApiError(status_code=400, detail="Invalid page number.")
    return page


async def list_highlights_endpoint(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    _book_or_404(user["id"], book_id)
    return JSONResponse({"highlights": reader_tools.list_highlights(user["id"], book_id)})


async def add_highlight_endpoint(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    book = _readable_or_403(user["id"], book_id)
    body = await _json_body(request)
    text = _text(body, "text", 20000)
    if not text:
        raise ApiError(status_code=400, detail="Select some text first.")
    try:
        item = reader_tools.add_highlight(
            user["id"], book_id, _page_param(body, book), text, body.get("color") or "yellow", body.get("anchor")
        )
    except ValueError as e:
        raise ApiError(status_code=400, detail=str(e))
    return JSONResponse(item)


async def update_highlight_endpoint(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    _book_or_404(user["id"], book_id)
    body = await _json_body(request)
    try:
        item = reader_tools.update_highlight(user["id"], book_id, request.path_params["hl_id"], body.get("color"))
    except ValueError as e:
        raise ApiError(status_code=400, detail=str(e))
    if item is None:
        raise ApiError(status_code=404, detail="Highlight not found.")
    return JSONResponse(item)


async def delete_highlight_endpoint(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    _book_or_404(user["id"], book_id)
    if not reader_tools.delete_highlight(user["id"], book_id, request.path_params["hl_id"]):
        raise ApiError(status_code=404, detail="Highlight not found.")
    return JSONResponse({"deleted": True})


async def export_highlights_pdf(request: Request):
    """All of a book's highlights as a PDF, sent to the user's chat (same pattern as the summary export)."""
    user = require_user(request)
    book_id = request.path_params["book_id"]
    book = _book_or_404(user["id"], book_id)
    items = reader_tools.list_highlights(user["id"], book_id)
    if not items:
        raise ApiError(status_code=400, detail="No highlights in this book yet.")
    title = book.get("title") or "Book"
    try:
        pdf_bytes = await asyncio.to_thread(
            pdf_export.generate_text_pdf, f"Highlights: {title}", reader_tools.highlights_as_text(title, items)
        )
    except Exception:
        logger.exception("Highlights PDF export failed for book_id=%s", book_id)
        raise ApiError(status_code=500, detail="Couldn't build the PDF. Please try again.")
    return await _deliver_file(request, user, pdf_bytes, safe_pdf_filename(f"{title} - Highlights"), f"🖍 Highlights -- {title}")


async def search_book_endpoint(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    book = _readable_or_403(user["id"], book_id)
    query = (request.query_params.get("q") or "").strip()
    if len(query) < 2 or len(query) > 200:
        raise ApiError(status_code=400, detail="Type at least 2 characters to search.")
    try:
        result = await asyncio.wait_for(
            asyncio.to_thread(reader_tools.search, book_id, book["pdf_path"], query), timeout=90
        )
    except asyncio.TimeoutError:
        raise ApiError(status_code=504, detail="The book is still being read for search. Try again in a moment.")
    except Exception:
        logger.exception("Search failed in book %s", book_id)
        raise ApiError(status_code=500, detail="Couldn't search this book. Please try again.")
    return JSONResponse(result)


def _chapter_at(book: dict, page: int | None) -> tuple[list[int], str]:
    """The chapter a page is in (index list and title), for a flashcard made while reading."""
    chapters = book.get("chapters") or []
    if page:
        for i in range(len(chapters) - 1, -1, -1):
            if (chapters[i].get("start_page") or 0) <= page:
                return [i], chapters[i].get("title") or f"Page {page}"
    return [], f"Page {page}" if page else "Selection"


async def explain_selection_endpoint(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    book = _readable_or_403(user["id"], book_id)
    body = await _json_body(request)
    passage = _text(body, "text", 6000)
    if len(passage) < 3:
        raise ApiError(status_code=400, detail="Select some text first.")
    page = _page_param(body, book, required=False)
    context = ""
    if page:
        try:
            pages = await asyncio.wait_for(asyncio.to_thread(reader_tools.page_texts, book_id, book["pdf_path"]), timeout=60)
            context = (pages[page - 1] if page <= len(pages) else "")[:6000]
        except Exception:
            logger.info("No page text for explain in %s p.%s", book_id, page)
    try:
        with subscriptions.metered(user["id"], "questions"):
            answer = await asyncio.wait_for(
                asyncio.to_thread(
                    reader_tools.explain, book.get("title") or "Book", page, passage, context,
                    subscriptions.get_language(user["id"]),
                ),
                timeout=60,
            )
    except subscriptions.QuotaExceeded as e:
        raise ApiError(status_code=402, detail=str(e))
    except asyncio.TimeoutError:
        raise ApiError(status_code=504, detail="That took too long (not counted). Please try again.")
    except Exception:
        logger.exception("Explain failed in book %s", book_id)
        raise ApiError(status_code=500, detail="Couldn't explain that just now (not counted). Please try again.")
    return JSONResponse({"answer": answer})


async def flashcards_from_selection_endpoint(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    book = _readable_or_403(user["id"], book_id)
    body = await _json_body(request)
    passage = _text(body, "text", 6000)
    if len(passage) < 20:
        raise ApiError(status_code=400, detail="Select a longer passage (a sentence or more) to make a flashcard.")
    page = _page_param(body, book, required=False)
    indices, chapter_title = _chapter_at(book, page)
    num = 1 if len(passage) < 400 else 3
    try:
        with subscriptions.metered(user["id"], "questions"):
            raw = await asyncio.wait_for(
                asyncio.to_thread(
                    chapter_ai.generate_flashcards, f"{book.get('title') or 'Book'}, page {page or '?'}", passage, num,
                    subscriptions.get_language(user["id"]),
                ),
                timeout=60,
            )
    except subscriptions.QuotaExceeded as e:
        raise ApiError(status_code=402, detail=str(e))
    except asyncio.TimeoutError:
        raise ApiError(status_code=504, detail="That took too long (not counted). Please try again.")
    except Exception:
        logger.exception("Flashcards from selection failed in book %s", book_id)
        raise ApiError(status_code=500, detail="Couldn't make flashcards just now (not counted). Please try again.")
    cards = flashcards.add_cards(user["id"], book_id, book.get("title") or "Book", chapter_title, indices, raw[:num])
    return JSONResponse({"cards": [{"front": c["front"], "back": c["back"]} for c in cards]})


# ---------------------------------------------------------------------------
# 8. Request a Book -- 📚 Request a Book button on the shelf itself (not one
# book's action grid, since the whole point is the customer doesn't have
# the book yet). See book_requests.py for the pending -> quoted ->
# delivered flow this kicks off; everything past this submission step
# (the admin's price quote, payment in the sales bot, delivery) happens
# in chat -- admin_flow.py (/pricebook, /deliverbook) and customer_flow.py
# (bookreq:accept/decline) -- since the customer
# needs a live message when the admin responds, which a mini app screen
# sitting open in the background can't reliably give them.
# ---------------------------------------------------------------------------

async def request_book_endpoint(request: Request):
    user = require_user(request)

    body = await _json_body(request)

    url = _text(body, "url", 2000)
    note = _text(body, "note", 5000)[:500]
    if not url:
        raise ApiError(status_code=400, detail="Please enter the book's URL.")
    if not (url.startswith("http://") or url.startswith("https://")):
        raise ApiError(status_code=400, detail="That doesn't look like a URL -- it should start with http:// or https://.")
    if len(url) > 2000:
        raise ApiError(status_code=400, detail="That URL is too long.")

    if not ADMIN_USER_IDS:
        raise ApiError(status_code=503, detail="This bot doesn't have an admin contact configured yet -- please try again later.")

    if book_requests.count_recent(user["id"]) >= book_requests.MAX_REQUESTS_PER_DAY:
        raise ApiError(
            status_code=429,
            detail=f"You've sent {book_requests.MAX_REQUESTS_PER_DAY} book requests today -- please wait for the admin to answer those.",
        )
    username = user.get("username")
    who = f"@{username}" if username else f"id {_person_id(user)}"
    # The request is kept under the Telegram chat (the quote and the book are
    # sent there) together with the data id whose shelf the book goes on.
    chat_id = _chat_id(user)
    record = book_requests.create_request(chat_id or user["id"], who, url, note, data_id=user["id"])

    note_line = f"\n\nNote from customer: {note}" if note else ""
    sent_to_any = False
    for admin_id in ADMIN_USER_IDS:
        try:
            await tg_bot.send_message(
                chat_id=admin_id,
                text=(
                    f"📚 Book request from {who} (id {record['user_id']}):\n\n{url}{note_line}\n\n"
                    f"Reply with: /pricebook {record['request_id']} <price in USD, e.g. 12.50>"
                ),
            )
            sent_to_any = True
        except TelegramAPIError:
            logger.warning("Failed to forward book request %s to admin %s", record["request_id"], admin_id)

    if not sent_to_any:
        raise ApiError(status_code=502, detail="Couldn't reach the admin right now -- please try again later.")

    if chat_id is not None:
        try:
            await tg_bot.send_message(
                chat_id=chat_id,
                text="📚 Your book request has been sent to the admin. You'll get a message right here in this chat once they quote a price.",
            )
        except TelegramAPIError:
            logger.warning("Failed to send book-request confirmation to chat_id=%s", chat_id)

    return JSONResponse({"sent": True, "request_id": record["request_id"]})


# ---------------------------------------------------------------------------
# App wiring
# ---------------------------------------------------------------------------

_WEBAPP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "webapp")


# ---------------------------------------------------------------------------
# Drugs: interactions + label Q&A
# ---------------------------------------------------------------------------
#
# The same two tools the bot's 💊 Drugs Info menu offers, exposed to the mini
# app so they can be used interactively -- typing a name with live
# suggestions, building up a drug list by tapping, asking follow-ups in a
# thread -- instead of as a turn-by-turn chat exchange. Both call exactly the
# functions the chat flows call (interaction_ai.analyze_interactions,
# drug_qa.answer_question), so there is one implementation of each and the
# answers cannot drift between the two surfaces.

_DRUG_LOOKUP_TIMEOUT_SECONDS = 15   # openFDA is either quick or not coming back
_DRUG_ANSWER_TIMEOUT_SECONDS = 55
# An interaction check writes a structured block per pair, so it gets longer.
_INTERACTION_ANSWER_TIMEOUT_SECONDS = 85
_DRUG_RESOLVE_TIMEOUT_SECONDS = 15
_MAX_INTERACTION_DRUGS = 15  # mirrors interaction_flow.MAX_DRUGS

# A ceiling on the whole interaction check, not just its parts. Fifteen
# sequential lookups at 15s each plus a 55s answer is over four minutes in
# the worst case, and nothing in front of this app is guaranteed to wait
# that long: a proxy that gives up first replaces our JSON with its own
# error page, which is how a failed check reached a user as a bare
# "Request failed (502)" with nothing to act on. Failing ourselves, in
# time, means the reason always comes from us.
_DRUG_TOTAL_BUDGET_SECONDS = 110


# Client-supplied conversation history is trimmed per turn to these.
_HISTORY_Q_CHARS = 4000
_HISTORY_A_CHARS = 12000


def _text(body: dict, key: str, max_len: int) -> str:
    """A string field: missing -> "", stripped; 400 if it isn't a string or is longer than max_len."""
    value = body.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ApiError(status_code=400, detail=f"Invalid {key}.")
    value = value.strip()
    if len(value) > max_len:
        raise ApiError(status_code=400, detail=f"That {key} is too long (max {max_len} characters).")
    return value


async def _json_body(request: Request) -> dict:
    try:
        body = await request.json()
    except Exception:
        raise ApiError(status_code=400, detail="Invalid JSON body.")
    if not isinstance(body, dict):
        raise ApiError(status_code=400, detail="Invalid JSON body.")
    return body


_RESOLVER_PER_HOUR = 30
_resolver_calls: dict[int, list[float]] = {}


def _resolver_allowed() -> bool:
    """
    "Did you mean" is an AI call, made on every miss and not counted
    against any allowance: limited per user, so a script of misses can't
    run up the AI bill (or openFDA's daily limit) for everyone.
    """
    uid = _request_user_id.get()
    if uid is None:
        return True
    now = time.time()
    calls = [t for t in _resolver_calls.get(uid, []) if now - t < 3600]
    if len(calls) >= _RESOLVER_PER_HOUR:
        _resolver_calls[uid] = calls
        return False
    calls.append(now)
    _resolver_calls[uid] = calls
    return True


async def _fetch_label(name: str) -> dict:
    """
    One drug's FDA label, or an ApiError carrying suggestions.

    A miss is answered with 404 plus the names Claude thinks were meant, so
    the mini app can offer them as buttons rather than making the user guess
    at the spelling again -- the same recovery the chat flow does with
    name_resolver, just handed to the client to render.
    """
    if drug_lookup.name_too_long(name):
        raise ApiError(status_code=400, detail=drug_lookup.TOO_LONG_MESSAGE)
    try:
        return await asyncio.wait_for(drug_lookup.lookup_drug(name), timeout=_DRUG_LOOKUP_TIMEOUT_SECONDS)
    except drug_lookup.DrugNotFoundError:
        if not _resolver_allowed():
            raise ApiError(
                status_code=404,
                detail={"message": f"No FDA label found for \"{name}\". Check the spelling.", "suggestions": []},
            )
        try:
            suggestions = await asyncio.wait_for(
                asyncio.to_thread(name_resolver.resolve_drug_names, name),
                timeout=_DRUG_RESOLVE_TIMEOUT_SECONDS,
            )
        except Exception:
            logger.exception("Drug name resolution failed for %r", name)
            suggestions = []
        raise ApiError(
            status_code=404,
            detail={"message": f"No FDA label found for \"{name}\".", "suggestions": suggestions},
        )
    except drug_lookup.DrugLookupRateLimitedError:
        raise ApiError(status_code=429, detail="openFDA is rate-limiting us right now. Please try again shortly.")
    except asyncio.TimeoutError:
        raise ApiError(status_code=504, detail=f"Looking up \"{name}\" took too long. Please try again.")
    except Exception:
        # drug_lookup handles httpx.TimeoutException and ConnectError itself
        # but nothing else, so a ProxyError, a read error or a malformed
        # response comes straight through here. Uncaught, that leaves the
        # request with no JSON body at all and the client showing a bare
        # status code. Everything unexpected becomes one honest 502 instead.
        logger.exception("openFDA lookup failed unexpectedly for %r", name)
        raise ApiError(
            status_code=502,
            detail=f"Couldn't reach the FDA label database for \"{name}\". Please try again in a moment.",
        )


def has_full_access(user_id: int) -> bool:
    """Logged in to an account, Premium, or the admin. Everyone else is a guest."""
    return subscriptions.is_premium(user_id)



async def _deliver_file(request: Request, user: dict, data: bytes, filename: str, caption: str):
    """
    An export: in Telegram it goes to the user's chat with the bot (the
    in-app WebView has no reliable download); on the website (the client
    sends X-Deliver: download) it comes back as the file itself.
    """
    if request.headers.get("x-deliver") == "download":
        media = "application/pdf" if filename.lower().endswith(".pdf") else "application/octet-stream"
        ascii_name = filename.encode("ascii", "ignore").decode().replace('"', "") or "export"
        return Response(data, media_type=media, headers={
            "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{urllib.parse.quote(filename)}",
            "Cache-Control": "no-store",
        })
    chat_id = _chat_id(user)
    if chat_id is None:
        raise ApiError(
            status_code=502,
            detail="Couldn't send that to your Telegram chat. Make sure you've started a chat with the bot, then try again.",
        )
    try:
        await tg_bot.send_document(chat_id=chat_id, document=BufferedInputFile(data, filename=filename), caption=caption)
    except TelegramAPIError:
        logger.exception("Failed to send %s to chat_id=%s", filename, chat_id)
        raise ApiError(
            status_code=502,
            detail="Couldn't send that to your Telegram chat. Make sure you've started a chat with the bot, then try again.",
        )
    return JSONResponse({"sent": True})


_EXPORTS_PER_HOUR = 60
_export_calls: dict[int, list[float]] = {}


def _export(endpoint):
    """PDF / Anki files are free for everyone (owner, 24 Dec 2026: no AI in them, only our own server's work), so only
    how many one person makes in an hour is limited."""
    async def guarded(request: Request):
        uid, now = require_user(request)["id"], time.time()
        if len(_export_calls) > 5000:   # forget who hasn't exported in the last hour
            for k in [k for k, v in _export_calls.items() if now - v[-1] >= 3600]:
                del _export_calls[k]
        calls = [t for t in _export_calls.get(uid, []) if now - t < 3600]
        if len(calls) >= _EXPORTS_PER_HOUR:
            raise ApiError(status_code=429, detail="That's a lot of files in one hour. Please try again later.")
        _export_calls[uid] = calls + [now]
        return await endpoint(request)
    guarded.__name__ = endpoint.__name__
    return guarded


def _full_only(endpoint, what: str):
    """Not for guests: the endpoint answers 403 with a pointer to logging in."""
    async def guarded(request: Request):
        user = require_user(request)
        if not has_full_access(user["id"]):
            raise ApiError(status_code=403, detail=f"{what} isn't available in guest mode. Log in (Shelf > Log in) for full access.",
                           limit="guest_mode")
        return await endpoint(request)
    guarded.__name__ = endpoint.__name__
    return guarded


def _save_drug_turn(
    user_id: int, topic_id, kind: str, drugs: list[str], question: str, answer: str, title: str, sources: list | None = None,
    data: dict | None = None,
) -> None:
    """Keep a Drugs-tab answer as a saved topic (best effort), like Ask-your-books answers."""
    if not ask_sessions.valid_id(topic_id) or not has_full_access(user_id):
        return  # guests' answers aren't saved
    try:
        ask_sessions.append_turn(
            user_id, topic_id, [{"book_id": f"drug:{d}", "title": d} for d in drugs], question, answer, sources or [],
            kind=kind, title=title, data=data,
        )
    except Exception:
        logger.exception("Couldn't save %s topic %s", kind, topic_id)


async def drug_search(request: Request):
    """Live name suggestions for the two inputs. Never an error: an empty
    list is a perfectly good answer to a half-typed word."""
    require_user(request)
    prefix = (request.query_params.get("q") or "").strip()
    if len(prefix) < 2:
        return JSONResponse({"names": []})
    if request.query_params.get("ix"):
        # The interaction checker's own list: only drugs it can actually check.
        try:
            found = await asyncio.to_thread(interaction_db.search, prefix[:80])
        except Exception:
            logger.exception("Interaction database search failed for %r (non-fatal)", prefix)
            found = []
        return JSONResponse({"names": [d["name"] for d in found], "hints": {d["name"]: d["hint"] for d in found if d["hint"]}})
    if request.query_params.get("ref"):
        # Drug LookUp: the drug reference's own names first (what it answers from).
        found = await asyncio.to_thread(drug_reference.search, prefix[:80], 10)
        if found:
            return JSONResponse({"names": [d["name"] for d in found], "hints": {d["name"]: d["hint"] for d in found if d["hint"]}})
    try:
        names = await asyncio.wait_for(drug_lookup.search_drug_names(prefix), timeout=_DRUG_LOOKUP_TIMEOUT_SECONDS)
    except Exception:
        # Autocomplete is a convenience; a failed suggestion fetch must not
        # look like a broken screen while the user is still typing.
        logger.info("Drug name search failed for %r (non-fatal)", prefix)
        names = []
    return JSONResponse({"names": names})


async def drug_resolve(request: Request):
    """
    Confirm one name against openFDA, at the moment it is added.

    Checking each name as it goes in, rather than when the whole check
    runs, is what keeps a typo cheap. Before this, adding "Sertralin"
    succeeded silently and the mistake only surfaced after a two-drug
    interaction check had been waited out -- a slow failure for something
    knowable in a second, and the one path through this endpoint that was
    both the slowest and the likeliest to be hit.

    Returns the label's own spelling on success, or 404 with suggestions,
    which is the same shape the other two endpoints use for a miss.
    """
    require_user(request)
    body = await _json_body(request)
    name = _text(body, "name", 200)
    if not name:
        raise ApiError(status_code=400, detail="Type a drug name first.")
    if body.get("ix"):
        return JSONResponse({"name": (await _ix_resolve(name))["name"]})
    sections = await _lookup_source(name)
    out = {"name": sections.get("_name") or name}
    if sections.get("_reference"):
        # The whole monograph, for reading it in full without spending a question.
        out["monograph"] = drug_reference.public(sections["_reference"])
    return JSONResponse(out)


async def _lookup_source(name: str) -> dict:
    """
    What Drug LookUp answers from: the drug reference monograph when the
    drug is in it (also by brand or everyday name), otherwise its FDA label.
    """
    if drug_lookup.name_too_long(name):
        raise ApiError(status_code=400, detail=drug_lookup.TOO_LONG_MESSAGE)
    ref = await asyncio.to_thread(
        lambda: drug_reference.lookup(drug_reference.resolve_any(name, patients.ALIASES.get(name.strip().lower())) or "")
    )
    if ref:
        return ref
    try:
        return await _fetch_label(name)
    except ApiError as e:
        if e.status_code == 404 and isinstance(e.detail, dict):
            close = [d["name"] for d in await asyncio.to_thread(drug_reference.search, name[:80], 5)]
            e.detail["message"] = f'"{name[:80]}" isn\'t in the drug reference or the FDA labels.'
            e.detail["suggestions"] = list(dict.fromkeys(close + list(e.detail.get("suggestions") or [])))[:8]
        raise


async def _ix_resolve(name: str, suggest: bool = True) -> dict:
    """
    The interaction database's drug for a typed name, or a 404 ApiError
    carrying the names that might have been meant.

    Tried in order: the database's own names and brands, the list of
    everyday names (paracetamol, salbutamol), then the FDA label of that
    name -- a brand the database does not list still has a label that gives
    its generic name.
    """
    if drug_lookup.name_too_long(name):
        raise ApiError(status_code=400, detail=drug_lookup.TOO_LONG_MESSAGE)
    found = await asyncio.to_thread(interaction_db.resolve_any, name, patients.ALIASES.get(name.strip().lower()))
    if found is None:
        try:
            sections = await asyncio.wait_for(drug_lookup.lookup_drug(name), timeout=_DRUG_LOOKUP_TIMEOUT_SECONDS)
            found = interaction_db.resolve_any(sections.get("_generic"), sections.get("_name"))
        except Exception:
            found = None
    if found is not None:
        return found
    suggestions = []
    if suggest:
        suggestions = [d["name"] for d in await asyncio.to_thread(interaction_db.search, name[:80], 6)]
        if not suggestions and _resolver_allowed():
            try:
                guesses = await asyncio.wait_for(
                    asyncio.to_thread(name_resolver.resolve_drug_names, name), timeout=_DRUG_RESOLVE_TIMEOUT_SECONDS,
                )
            except Exception:
                logger.exception("Drug name resolution failed for %r", name)
                guesses = []
            for g in guesses:
                d = interaction_db.resolve_any(g, patients.ALIASES.get(str(g).strip().lower()))
                if d and d["name"] not in suggestions:
                    suggestions.append(d["name"])
    raise ApiError(
        status_code=404,
        detail={"message": f"\"{name}\" isn't in the interaction database.", "suggestions": suggestions},
    )


async def drug_interactions(request: Request):
    user = require_user(request)
    body = await _json_body(request)

    raw_names = body.get("names")
    if not isinstance(raw_names, list):
        raise ApiError(status_code=400, detail="Invalid drug list.")
    names, seen = [], set()
    for raw in raw_names:
        if not isinstance(raw, str):
            raise ApiError(status_code=400, detail="Invalid drug list.")
        name = raw.strip()
        if name and name.lower() not in seen:
            seen.add(name.lower())
            names.append(name)
    if not names:
        raise ApiError(status_code=400, detail="Add at least one drug to check.")
    if len(names) > _MAX_INTERACTION_DRUGS:
        raise ApiError(
            status_code=400,
            detail=f"That's more than {_MAX_INTERACTION_DRUGS} drugs -- checking every pair beyond that "
            "produces a wall of text nobody reads. Remove a few.",
        )

    async def run() -> dict:
        entries = [await _ix_resolve(name) for name in names]
        # Counted only here, once every drug was found. (A guest's checks
        # come out of their questions -- see subscriptions._bucket.)
        with subscriptions.metered(user["id"], "interactions"):
            return await asyncio.to_thread(interaction_db.check, entries)

    try:
        result = await asyncio.wait_for(run(), timeout=_DRUG_TOTAL_BUDGET_SECONDS)
    except subscriptions.QuotaExceeded as e:
        raise ApiError(status_code=402, detail=str(e))
    except ApiError:
        raise  # a 404 from a name already says exactly what went wrong
    except asyncio.TimeoutError:
        raise ApiError(
            status_code=504,
            detail=f"Checking {len(names)} drugs took too long. Try again, or with fewer drugs at once.",
        )
    except Exception:
        logger.exception("Mini app interaction check failed")
        raise ApiError(status_code=500, detail="Couldn't check those interactions just now (not counted). Please try again.")

    resolved = result["drugs"]
    label = " + ".join(resolved)
    answer = result.pop("markdown")
    # The saved copy keeps only which drugs were checked: the cards are
    # rebuilt from the database when the check is reopened (see ask_topic).
    _save_drug_turn(
        user["id"], body.get("topic_id"), "interactions", resolved, f"Interactions: {label}", answer, title=label,
        data={"engine": result["engine"], "drugs": resolved},
    )
    return JSONResponse({"answer": answer, "result": result, "drugs": resolved})


# ---------------------------------------------------------------------------
# Patient medication lists -- patients.py
# ---------------------------------------------------------------------------

_PATIENT_REVIEW_TIMEOUT_SECONDS = 110

def _patient_or_404(user_id: int, pid: str) -> dict:
    p = patients.get(user_id, pid)
    if p is None:
        raise ApiError(status_code=404, detail="This patient is no longer in your list.")
    return p


async def _patient_drugs(p: dict) -> tuple[list[dict], list[str], list[str]]:
    """(drugs, unresolved, limited): what the app itself holds on each drug. Nothing is fetched."""
    return await asyncio.to_thread(patients.drug_records, p)


def _patient_result(user_id: int, p: dict, drugs: list[dict], unresolved: list[str], limited: list[str]) -> dict:
    review = p.get("review") or None
    fresh = bool(review) and review.get("signature") == patients.signature(p)
    if fresh:
        judged = {a["drugs"][0].lower() for a in review["dose_alerts"] if a["type"] == "dose"}
        judged |= {o["drug"].lower() for o in review.get("ok") or []}
        # The AI read the dose against the label: its verdict replaces the generic "check the dose" notes.
        own = [a for a in patients.patient_alerts(p, drugs)
               if not (a["key"].split("|")[0] in ("renal", "hepatic") and a["drugs"][0].lower() in judged)]
        alerts = [dict(a) for a in review["interactions"] + review["dose_alerts"]] + own
    else:
        alerts = patients.quick_alerts(p, drugs)
    alerts = patients.sort_alerts(patients.apply_dismissals(p, alerts))
    tally = patients.counts(alerts)
    if tally != (p.get("counts") or {}):
        patients.update(user_id, p["id"], lambda rec: rec.__setitem__("counts", tally))
    return {
        "patient": patients.public(p), "alerts": alerts, "kidney": patients.kidney(p), "unresolved": unresolved,
        "limited": limited,
        "review": {
            "at": review.get("at"), "fresh": fresh, "summary": review.get("summary") if fresh else "",
            "ok": review.get("ok") if fresh else [], "missing": review.get("missing") if fresh else [],
        } if review else None,
        "reasons": patients.DISMISS_REASONS,
    }


async def patients_list(request: Request):
    user = require_user(request)
    items = patients.list_patients(user["id"])
    limit = patients.MAX_PATIENTS
    return JSONResponse({"patients": items, "limit": limit, "can_add": len(items) < limit,
                         "max_drugs": patients.MAX_DRUGS})


async def patient_create(request: Request):
    user = require_user(request)
    try:
        p = patients.put(user["id"], patients.clean(await _json_body(request)), limit=patients.MAX_PATIENTS)
    except patients.PatientError as e:
        raise ApiError(status_code=400, detail=str(e))
    return JSONResponse({"patient": patients.public(p)})


async def patient_check(request: Request):
    """
    The patient and their alerts from the fixed rules (free). With a body,
    the record is saved first -- one round trip per edit.
    """
    user = require_user(request)
    p = _patient_or_404(user["id"], request.path_params["patient_id"])
    if request.method == "PUT":
        try:
            p = patients.put(user["id"], patients.clean(await _json_body(request), old=p))
        except patients.PatientError as e:
            raise ApiError(status_code=400, detail=str(e))
    drugs, unresolved, limited = await _patient_drugs(p)
    return JSONResponse(await asyncio.to_thread(_patient_result, user["id"], p, drugs, unresolved, limited))


async def patient_delete(request: Request):
    user = require_user(request)
    patients.delete(user["id"], _patient_or_404(user["id"], request.path_params["patient_id"])["id"])
    return JSONResponse({"ok": True})


async def patient_review(request: Request):
    """The full review: the interaction checker's AI pass and a dose review. One question from the allowance."""
    user = require_user(request)
    p = _patient_or_404(user["id"], request.path_params["patient_id"])
    if not p["drugs"]:
        raise ApiError(status_code=400, detail="Add at least one drug first.")
    drugs, unresolved, limited = await _patient_drugs(p)
    if not drugs:
        raise ApiError(status_code=404, detail="No FDA label was found for these drugs, so there is nothing to review.")
    language = subscriptions.get_language(user["id"])
    sig = patients.signature(p)

    async def interactions():
        return await asyncio.to_thread(patients.interaction_alerts, drugs)

    try:
        with subscriptions.metered(user["id"], "questions"):
            ix, dose = await asyncio.wait_for(
                asyncio.gather(interactions(), asyncio.to_thread(patients.dose_review, p, drugs, language)),
                timeout=_PATIENT_REVIEW_TIMEOUT_SECONDS,
            )
    except subscriptions.QuotaExceeded as e:
        raise ApiError(status_code=402, detail=str(e))
    except patients.PatientError as e:
        raise ApiError(status_code=502, detail=f"{e} (not counted)")
    except asyncio.TimeoutError:
        raise ApiError(status_code=504, detail="The review took too long (not counted). Please try again.")
    except Exception:
        logger.exception("Patient review failed")
        raise ApiError(status_code=500, detail="Couldn't review this list just now (not counted). Please try again.")

    review = {"at": int(time.time()), "signature": sig, "interactions": ix, "dose_alerts": dose["alerts"],
              "ok": dose["ok"], "summary": dose["summary"], "missing": dose["missing"]}
    p = patients.update(user["id"], p["id"], lambda rec: rec.__setitem__("review", review)) or p
    return JSONResponse(await asyncio.to_thread(_patient_result, user["id"], p, drugs, unresolved, limited))


async def patient_dismiss(request: Request):
    user = require_user(request)
    p = _patient_or_404(user["id"], request.path_params["patient_id"])
    body = await _json_body(request)
    key = _text(body, "key", 200)
    if not key:
        raise ApiError(status_code=400, detail="Invalid alert.")

    def change(rec):
        dismissed = rec.setdefault("dismissed", {})
        if body.get("restore"):
            dismissed.pop(key, None)
        else:
            severity = body.get("severity") if body.get("severity") in patients.RANK else "possible"
            dismissed[key] = {"reason": _text(body, "reason", 120), "severity": severity, "at": int(time.time())}
            for stale in sorted(dismissed, key=lambda k: dismissed[k]["at"])[:-200]:
                dismissed.pop(stale)

    p = patients.update(user["id"], p["id"], change) or p
    drugs, unresolved, limited = await _patient_drugs(p)
    return JSONResponse(await asyncio.to_thread(_patient_result, user["id"], p, drugs, unresolved, limited))


async def patient_export(request: Request):
    user = require_user(request)
    p = _patient_or_404(user["id"], request.path_params["patient_id"])
    drugs, unresolved, limited = await _patient_drugs(p)
    result = await asyncio.to_thread(_patient_result, user["id"], p, drugs, unresolved, limited)
    review = p.get("review") if (result["review"] or {}).get("fresh") else None
    title = f"Medication review: {p['label']}"
    try:
        pdf_bytes = await asyncio.to_thread(
            pdf_export.generate_text_pdf, title, patients.report_text(p, result["alerts"], review, unresolved, limited)
        )
    except Exception:
        logger.exception("Patient review PDF export failed")
        raise ApiError(status_code=500, detail="Couldn't build the PDF. Please try again.")
    return await _deliver_file(request, user, pdf_bytes, safe_pdf_filename(title), f"📋 {title}")


async def drug_ask(request: Request):
    user = require_user(request)
    body = await _json_body(request)

    name = _text(body, "drug", 200)
    question = _text(body, "question", 4000)
    if not name:
        raise ApiError(status_code=400, detail="Which drug is the question about?")
    if not question:
        raise ApiError(status_code=400, detail="Question can't be empty.")

    # Client-supplied conversation state for this drug, so a follow-up
    # ("and in renal impairment?") does not have to repeat itself. Untrusted
    # like any other body field, so it is validated shape-first.
    raw_history = body.get("history") or []
    if not isinstance(raw_history, list):
        raise ApiError(status_code=400, detail="Invalid history.")
    history = []
    for turn in raw_history[-drug_qa.MAX_HISTORY_TURNS:]:
        if not isinstance(turn, dict):
            raise ApiError(status_code=400, detail="Invalid history entry.")
        q, a = turn.get("question"), turn.get("answer")
        if not isinstance(q, str) or not isinstance(a, str):
            raise ApiError(status_code=400, detail="Invalid history entry.")
        history.append({"question": q[:_HISTORY_Q_CHARS], "answer": a[:_HISTORY_A_CHARS]})

    # Websites the admin logged the bot in to (web_sources.py), ticked by the
    # user: searched for this drug and question, and cited next to the label.
    raw_webs = body.get("web_ids") or []
    if not isinstance(raw_webs, list) or len(raw_webs) > 5:
        raise ApiError(status_code=400, detail="Invalid websites.")
    webs = []
    for wid in dict.fromkeys(w for w in raw_webs if isinstance(w, str)):
        site = web_sources.get_site(wid[4:]) if wid.startswith("web:") and web_sources.valid_id(wid[4:]) else None
        if site is None or not site.get("enabled") or not site.get("search_url"):
            continue  # switched off since the list was loaded: just not searched
        webs.append({"id": wid[4:], "title": site["name"]})

    sections = await _lookup_source(name)
    resolved = sections.get("_name") or name

    web_passages, skipped = [], []
    if webs:
        # Before any paid work: searching the websites costs an AI call and
        # browser time, and used to run even for someone out of questions.
        try:
            subscriptions.check(user["id"], "questions")
        except subscriptions.QuotaExceeded as e:
            raise ApiError(status_code=402, detail=str(e))
        terms = await web_sources.search_terms(f"{resolved}: {question}")
        if resolved.lower() not in terms.lower():
            terms = f"{resolved} {terms}"[:200]
        sources = [
            (w["title"], web_sources.passages(w["id"], terms), _WEB_FETCH_TIMEOUT_SECONDS) for w in webs
        ]
        results = await asyncio.gather(
            *(asyncio.wait_for(coro, timeout=limit) for _, coro, limit in sources), return_exceptions=True
        )
        for (title, _, _), r in zip(sources, results):
            if isinstance(r, BaseException):
                logger.warning("Source %s failed for a drug question: %r", title, r)
                skipped.append(title)
            else:
                web_passages += r
        web_passages = web_passages[:drug_qa.MAX_WEB_PASSAGES]

    try:
        with subscriptions.metered(user["id"], "questions"):
            answer = await asyncio.wait_for(
                asyncio.to_thread(
                    drug_qa.answer_question,
                    resolved,
                    sections,
                    question,
                    history,
                    subscriptions.get_language(user["id"]),
                    web_passages,
                ),
                timeout=_DRUG_ANSWER_TIMEOUT_SECONDS,
            )
    except subscriptions.QuotaExceeded as e:
        raise ApiError(status_code=402, detail=str(e))
    except asyncio.TimeoutError:
        raise ApiError(status_code=504, detail="That question took too long to answer. Please try again.")
    except drug_qa.DrugQAError as e:
        raise ApiError(status_code=409, detail=str(e))
    except Exception:
        logger.exception("Mini app drug Q&A failed for %r", resolved)
        raise ApiError(status_code=500, detail="Couldn't answer that just now (not counted). Please try again.")

    sources = [
        {"n": i, "title": p["title"], "url": p["url"], "text": p["text"][:600]} for i, p in enumerate(web_passages, 1)
    ]
    _save_drug_turn(
        user["id"], body.get("topic_id"), "drug", [resolved], question, answer, title=f"{resolved}: {question}", sources=sources
    )
    return JSONResponse({"answer": answer, "drug": resolved, "sources": sources, "skipped": skipped})


async def shared_book_library_toggle(request: Request):
    """Add a specialty book to My books, or take it off (it stays in its specialty)."""
    user = require_user(request)
    book_id = request.path_params["book_id"]
    shared = shared_library.get_book(book_id) if shared_library.is_shared_id(book_id) else None
    if shared is None:
        raise ApiError(status_code=404, detail="This book isn't in the library anymore.")
    body = await _json_body(request)
    if body.get("on"):
        _require_library(user["id"], book_id)
    entry = library.set_in_library(user["id"], book_id, shared, bool(body.get("on")))
    return JSONResponse({"book_id": book_id, "in_library": bool(entry.get("in_library"))})


async def drug_websites(request: Request):
    """The websites Drug LookUp can also search, and whether this user manages them (the admin)."""
    user = require_user(request)
    sites = [{"id": s["book_id"], "title": s["title"]} for s in web_sources.ask_sources()]
    return JSONResponse({"sites": sites, "is_admin": web_sources.ENABLED and subscriptions.is_admin(user["id"])})


# ---------------------------------------------------------------------------
# 💬 Ask tab: one question across several books, and specialty libraries
# ---------------------------------------------------------------------------
# A user ticks any mix of their own indexed books and the admin-provided
# books of a specialty (shared_library.py), then asks once. Shared books are
# answer sources only -- no endpoint here returns their file.

_MULTI_ASK_TIMEOUT_SECONDS = 75  # several indexes to load and search, then one answer
_WEB_FETCH_TIMEOUT_SECONDS = 45  # one website: search, then read its top results (web_sources.py)


def _require_admin(request: Request) -> dict:
    if getattr(request.state, "panel_admin", False) is True:   # set only by panel_admin(), after the key was checked
        return {"id": 0, "panel": True}
    user = require_user(request)
    if not subscriptions.is_admin(user["id"]):
        raise ApiError(status_code=403, detail="Only the admin can change the specialty libraries.")
    _panel_lock_check(user)
    return user


def _panel_lock_check(user: dict) -> None:
    """🔐 The admin panel's 🔒 Lock Telegram admin (panel_link.py): admin calls are refused while it is on, from the
    Mini App AND the website (security review M2: an admin website session can be made from Telegram alone, by setting an
    admin account's password from the Telegram admin panel before the lock)."""
    if panel_link.locked_now():
        raise ApiError(status_code=423, detail=panel_link.LOCK_TEXT)


def _shared_catalog() -> list[dict]:
    """shared_library.catalog() plus each book's live indexing state from the job table."""
    cat = shared_library.catalog()
    for spec in cat:
        for b in spec["books"]:
            job = get_job(b["book_id"], "index") or {}
            b["indexing"] = job.get("status") == "running"
            b["progress"] = job.get("progress") if b["indexing"] else None
    return cat


async def ask_library(request: Request):
    user = require_user(request)
    my_books = [
        {
            "book_id": bid,
            "title": b["title"],
            "page_count": b.get("page_count"),
            "qa_indexed": bool(b.get("qa_indexed")),
            "series": b.get("series"),
            "volume": b.get("volume"),
        }
        for bid, b in library.own_books(user["id"]).items()
    ]
    # Volumes of one book sort together, in volume order.
    my_books.sort(key=lambda b: ((b["series"] or b["title"]).lower(), b["volume"] or 0))
    return JSONResponse(
        {
            "my_books": my_books,
            "specialties": _shared_catalog(),
            "is_admin": subscriptions.is_admin(user["id"]),
            "library_access": subscriptions.library_access(user["id"]),  # False: shown locked (a plan opens them)
            "in_library": library.library_shared_ids(user["id"]),  # specialty books added to My books
            # Admin only: the standard books per specialty, to upload into the library.
            "recommended": recommended_books.RECOMMENDED if subscriptions.is_admin(user["id"]) else None,
            "max_books": pdf_qa.MAX_BOOKS_PER_QUESTION,
            "max_upload_mb": _upload_limit(user["id"]) // 1024 // 1024,
        }
    )


async def ask_multi(request: Request):
    user = require_user(request)
    body = await _json_body(request)
    question = _text(body, "question", 4000)
    raw_ids = body.get("book_ids")
    if not question:
        raise ApiError(status_code=400, detail="Question can't be empty.")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise ApiError(status_code=400, detail="Tick at least one book to ask.")
    if len(raw_ids) > pdf_qa.MAX_BOOKS_PER_QUESTION:
        raise ApiError(
            status_code=400,
            detail=f"That's more than {pdf_qa.MAX_BOOKS_PER_QUESTION} books at once. Untick a few.",
        )

    # Every id is resolved against what THIS user may read: their own
    # shelf, or the shared libraries. An id that is neither is refused, so
    # a guessed id can never reach another user's book.
    books, seen = [], set()
    for bid in raw_ids:
        if not isinstance(bid, str) or bid in seen:
            continue
        seen.add(bid)
        if shared_library.is_shared_id(bid):
            _require_library(user["id"], bid)
        if bid.startswith("web:"):
            continue  # websites moved to Drug LookUp; an old saved selection just drops them
        book = shared_library.get_book(bid) if shared_library.is_shared_id(bid) else library.get_book(user["id"], bid)
        if book is None:
            raise ApiError(status_code=404, detail="One of the selected books isn't available anymore. Refresh and try again.")
        if not book.get("qa_indexed"):
            raise ApiError(status_code=409, detail=f"\"{book['title']}\" isn't indexed for questions yet.")
        books.append({"book_id": bid, "title": book["title"]})
    if not books:
        raise ApiError(status_code=400, detail="Tick at least one book to ask.")
    if len(books) > 1:
        try:
            subscriptions.require_feature(user["id"], "multi_book")
        except subscriptions.FeatureNotInPlan as e:
            raise ApiError(status_code=403, detail=str(e))

    raw_history = body.get("history") or []
    if not isinstance(raw_history, list):
        raise ApiError(status_code=400, detail="Invalid history.")
    history = []
    for turn in raw_history[-pdf_qa.MAX_HISTORY_TURNS:]:
        if not isinstance(turn, dict) or not isinstance(turn.get("question"), str) or not isinstance(turn.get("answer"), str):
            raise ApiError(status_code=400, detail="Invalid history entry.")
        history.append({"question": turn["question"][:_HISTORY_Q_CHARS], "answer": turn["answer"][:_HISTORY_A_CHARS]})

    try:
        with subscriptions.metered(user["id"], "questions"):  # one question, however many books
            result = await asyncio.wait_for(
                pdf_qa.answer_question_multi(
                    books, question, history=history, language=subscriptions.get_language(user["id"]),
                ),
                timeout=_MULTI_ASK_TIMEOUT_SECONDS,
            )
    except subscriptions.QuotaExceeded as e:
        raise ApiError(status_code=402, detail=str(e))
    except asyncio.TimeoutError:
        raise ApiError(status_code=504, detail="That took too long and wasn't counted. Try again, or with fewer books.")
    except pdf_qa.IndexingError as e:
        raise ApiError(status_code=409, detail=f"{e} (Not counted.)")
    except Exception:
        logger.exception("Multi-book Q&A failed for books=%s", [b["book_id"] for b in books])
        raise ApiError(status_code=500, detail="Something went wrong answering that (not counted). Please try again.")

    # Saved under the client's topic id, so the whole topic can be reopened,
    # continued or exported later. Best effort: a failed save must not cost
    # the user the answer they just got.
    topic_id = body.get("topic_id")
    if ask_sessions.valid_id(topic_id) and has_full_access(user["id"]):  # guests' answers aren't saved
        try:
            ask_sessions.append_turn(user["id"], topic_id, books, question, result["answer"], result["sources"])
        except Exception:
            logger.exception("Couldn't save Ask topic %s", topic_id)
    return JSONResponse(result)


def _start_shared_index(book_id: str) -> bool:
    """Index a shared book in the background; the result is recorded on its registry entry."""
    book = shared_library.get_book(book_id)
    if book is None:
        return False

    async def job():
        def progress(text):
            set_job_progress(book_id, "index", text)

        try:
            num_chunks = await asyncio.wait_for(
                pdf_qa.build_index(book["pdf_path"], book_id, book["title"], progress_cb=_async_progress(progress)),
                timeout=scaled_timeout(QA_INDEXING_TIMEOUT_SECONDS, book.get("page_count") or 0),
            )
        except pdf_qa.IndexingError as e:
            shared_library.set_index_error(book_id, str(e))
            raise RuntimeError(str(e))
        except asyncio.TimeoutError:
            shared_library.set_index_error(book_id, "Indexing took too long and was stopped.")
            raise
        except Exception:
            shared_library.set_index_error(book_id, "Indexing failed unexpectedly.")
            raise
        shared_library.mark_indexed(book_id, num_chunks)
        logger.info("Specialty book %s is ready to ask (%d passages)", book_id, num_chunks)
        # Divide it into chapters once, for every user who opens it --
        # otherwise each would pay (and wait) for the same division.
        if not (shared_library.get_book(book_id) or {}).get("chapters"):
            set_job_progress(book_id, "index", "Finding chapters...")
            try:
                chapters = await asyncio.wait_for(
                    asyncio.to_thread(detect_chapters_cached, book["pdf_path"]),
                    timeout=scaled_timeout(CHAPTER_DIVISION_TIMEOUT_SECONDS, book.get("page_count") or 0),
                )
                shared_library.set_chapters(book_id, compute_chapter_ranges(chapters, book.get("page_count") or 1))
            except Exception:
                logger.exception("Chapter division for shared book %s failed (non-fatal)", book_id)
        return {"num_chunks": num_chunks}

    shared_library.set_index_error(book_id, None)
    return start_job(book_id, "index", job())


def _shared_error(e: Exception) -> ApiError:
    return ApiError(status_code=400, detail=str(e))


async def shared_add_specialty(request: Request):
    _require_admin(request)
    body = await _json_body(request)
    try:
        name = shared_library.add_specialty(body.get("name"))
    except shared_library.SharedLibraryError as e:
        raise _shared_error(e)
    return JSONResponse({"name": name, "specialties": _shared_catalog()})


async def shared_remove_specialty(request: Request):
    _require_admin(request)
    body = await _json_body(request)
    try:
        shared_library.remove_specialty(body.get("name"))
    except shared_library.SharedLibraryError as e:
        raise _shared_error(e)
    return JSONResponse({"specialties": _shared_catalog()})


async def shared_upload(request: Request):
    """Admin uploads a PDF straight into a specialty; it is indexed automatically."""
    user = _require_admin(request)
    dest_path, page_count, form, filename = await _save_uploaded_pdf(request, shared_library.BOOKS_DIR)
    try:
        specialty = shared_library.clean_specialty_name(form.get("specialty"))
        title = " ".join(str(form.get("title") or "").split())[:200] or os.path.splitext(filename)[0] or "Untitled book"
        book_id = shared_library.add_book(specialty, title, dest_path, page_count, added_by=user["id"])
        book_store.upload_async(dest_path)  # the lasting copy, in the bucket
    except shared_library.SharedLibraryError as e:
        _safe_remove(dest_path)
        raise _shared_error(e)
    _start_shared_index(book_id)
    return JSONResponse({"book_id": book_id, "specialties": _shared_catalog()})


async def shared_publish(request: Request):
    """Admin copies a book from their OWN shelf into a specialty (reusing its index when it has one)."""
    user = _require_admin(request)
    body = await _json_body(request)
    book = _book_or_404(user["id"], body.get("book_id") if isinstance(body.get("book_id"), str) else "")
    try:
        specialty = shared_library.clean_specialty_name(body.get("specialty"))
    except shared_library.SharedLibraryError as e:
        raise _shared_error(e)
    await asyncio.to_thread(book_store.ensure_local, book["pdf_path"])
    if not os.path.exists(book["pdf_path"]):
        raise ApiError(status_code=404, detail="That book's file is missing on the server.")

    new_id = shared_library.new_book_id()
    dest_path = os.path.join(shared_library.BOOKS_DIR, f"{new_id}.pdf")
    os.makedirs(shared_library.BOOKS_DIR, exist_ok=True)
    # A real copy, not a link: deleting the shelf book later must not take
    # the shared one with it.
    await asyncio.to_thread(shutil.copyfile, book["pdf_path"], dest_path)
    try:
        shared_library.add_book(
            specialty, book["title"], dest_path, book.get("page_count") or 0, user["id"], book_id=new_id,
            series=book.get("series"), volume=book.get("volume"),
        )
        book_store.upload_async(dest_path)  # the lasting copy, in the bucket
    except shared_library.SharedLibraryError as e:
        _safe_remove(dest_path)
        raise _shared_error(e)

    copied = book.get("qa_indexed") and await asyncio.to_thread(pdf_qa.copy_index, body["book_id"], new_id)
    if copied:
        shared_library.mark_indexed(new_id, book.get("num_chunks") or 0)
    else:
        _start_shared_index(new_id)
    return JSONResponse({"book_id": new_id, "specialties": _shared_catalog()})


async def shared_reindex(request: Request):
    _require_admin(request)
    book_id = request.path_params["book_id"]
    if shared_library.get_book(book_id) is None:
        raise ApiError(status_code=404, detail="Book not found.")
    return JSONResponse({"started": _start_shared_index(book_id), "specialties": _shared_catalog()})


async def shared_delete_book(request: Request):
    _require_admin(request)
    book_id = request.path_params["book_id"]
    if (get_job(book_id, "index") or {}).get("status") == "running":
        raise ApiError(status_code=409, detail="This book is still being indexed. Remove it once that finishes.")
    if shared_library.remove_book(book_id) is None:
        raise ApiError(status_code=404, detail="Book not found.")
    pdf_qa.delete_index(book_id)
    covers.delete_covers(book_id)
    return JSONResponse({"specialties": _shared_catalog()})


# ---------------------------------------------------------------------------
# Chunked uploads (shelf books and, for admins, specialty-library books)
# ---------------------------------------------------------------------------
# A single multipart POST was slow in three ways: Starlette spooled the
# whole body to a temp file before our code saw a byte, the file was then
# copied a second time onto the volume, and on a slow or high-latency link
# (Telegram's WebView on mobile data, far from the server) one TCP stream
# can't use the connection's full bandwidth -- and one dropped connection
# meant starting over.
#
# Now the client splits the file into 8 MB chunks and sends several at
# once; each chunk is written straight to its offset in the final file on
# the volume, a failed chunk is retried on its own, and "finish" only has
# to check the PDF and register it. The old /api/upload stays for clients
# still running a cached older app.js.

# 1 MB parts, sent 4 at a time by the client. Telegram's WebView sends them all
# over ONE HTTP/2 connection, so more in flight adds no speed -- and when that
# connection drops, every part in flight is lost. Small parts, few at a time,
# lose little. (Older note: on a slow mobile link a dropped
# connection loses at most one small part, and more parallel streams use a
# high-latency route (far from the Amsterdam server) better than fewer.
UPLOAD_CHUNK_BYTES = 1 * 1024 * 1024
_WRITE_BUFFER_BYTES = 1024 * 1024
_UPLOAD_TTL_SECONDS = 2 * 3600
_UPLOAD_MAX_LIFETIME_SECONDS = 6 * 3600  # however busy, an upload can't hold its space forever
_MAX_OPEN_UPLOADS_PER_USER = 3
_uploads: dict[str, dict] = {}

# Parts are assembled here, not at the book's final path, so an abandoned
# upload can't leave a file behind in someone's library; the finished file
# is moved into place only after it passed the checks. Each upload's state
# is kept next to its parts ({id}.json), so a restart -- every deploy is
# one -- doesn't lose an upload in progress: the client's next part picks
# it up again. Leftovers older than the longest an upload may live are
# removed at startup.
_UPLOAD_PARTS_DIR = os.path.join(STORAGE_DIR, "_uploads")
os.makedirs(_UPLOAD_PARTS_DIR, exist_ok=True)
_UPLOAD_ID_RE = re.compile(r"[0-9a-f]{32}")


def _sweep_upload_leftovers() -> None:
    cutoff = time.time() - 6 * 3600
    for name in os.listdir(_UPLOAD_PARTS_DIR):
        path = os.path.join(_UPLOAD_PARTS_DIR, name)
        try:
            if os.path.getmtime(path) < cutoff:
                os.remove(path)
        except OSError:
            pass


_sweep_upload_leftovers()


def _upload_meta_path(upload_id: str) -> str:
    return os.path.join(_UPLOAD_PARTS_DIR, f"{upload_id}.json")


def _save_upload_meta(upload_id: str, up: dict) -> None:
    data = {k: v for k, v in up.items() if k not in ("writers", "closed", "received")}
    data["received"] = sorted(up["received"])
    tmp = f"{_upload_meta_path(upload_id)}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, _upload_meta_path(upload_id))
    except OSError:
        logger.exception("Couldn't save the state of upload %s", upload_id)
        _safe_remove(tmp)


def _load_upload(upload_id: str) -> dict | None:
    """An upload from before a restart, if its parts file and state are still here."""
    if not _UPLOAD_ID_RE.fullmatch(upload_id or ""):
        return None
    try:
        with open(_upload_meta_path(upload_id)) as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    if not os.path.exists(data.get("path") or ""):
        return None
    data["received"] = set(data.get("received") or [])
    data["writers"] = 0
    data["closed"] = False
    _uploads[upload_id] = data
    logger.info("Upload %s picked up again after a restart (%d/%d parts)", upload_id, len(data["received"]), data["chunks"])
    return data


def _expire_uploads() -> None:
    now = time.time()
    for uid, u in list(_uploads.items()):
        if u["writers"]:
            continue
        if now - u["touched"] > _UPLOAD_TTL_SECONDS or now - u["started"] > _UPLOAD_MAX_LIFETIME_SECONDS:
            _uploads.pop(uid, None)
            u["closed"] = True
            _safe_remove(u["path"])
            _safe_remove(_upload_meta_path(uid))
            if u.get("direct"):
                threading.Thread(target=book_store.abort_direct_upload, args=(u["direct"]["key"], u["direct"]["mpu"]), daemon=True).start()


async def upload_start(request: Request):
    user = require_user(request)
    body = await _json_body(request)
    _expire_uploads()

    size = body.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise ApiError(status_code=400, detail="Invalid file size.")
    max_bytes = _upload_limit(user["id"])   # 🎁 lower for a website guest (its trial)
    limit_mb = max_bytes // 1024 // 1024
    if size > max_bytes:
        raise ApiError(status_code=413, detail=f"That file is over the {limit_mb}MB limit.")
    filename = safe_pdf_filename(body.get("filename"))
    title = " ".join(str(body.get("title") or "").split())[:200] or os.path.splitext(filename)[0] or "Untitled book"
    # One volume of a multi-volume book: stored under the book's own title
    # (the series) with its number, and titled "<series> — Volume N".
    series, volume = library.volume_fields(body.get("series"), body.get("volume"))
    if series:
        title = library.volume_title(series, volume)

    target = body.get("target") or "shelf"
    if target == "shared":
        if not subscriptions.is_admin(user["id"]):
            raise ApiError(status_code=403, detail="Only the admin can change the specialty libraries.")
        _panel_lock_check(user)
        try:
            specialty = shared_library.clean_specialty_name(body.get("specialty"))
        except shared_library.SharedLibraryError as e:
            raise _shared_error(e)
        dest_dir = shared_library.BOOKS_DIR
    elif target == "shelf":
        specialty = None
        # Checked now so a free user with a full shelf isn't made to upload
        # 300 MB first; checked again at finish, which is what enforces it.
        try:
            subscriptions.check_shelf_capacity(user["id"], library.count_toward_shelf_limit(user["id"]))
        except subscriptions.ShelfLimitReached as e:
            raise ApiError(status_code=402, detail=str(e))
        dest_dir = os.path.join(user_dir(user["id"]), "library")
    else:
        raise ApiError(status_code=400, detail="Invalid upload target.")

    # An upload the app gave up on (closed, cancelled, failed) is kept for a
    # while so it can resume after a restart -- but it must not block a new
    # one: at the limit, this user's idle uploads (nothing received for a
    # minute) make room, oldest first.
    mine = sorted(
        ((uid, u) for uid, u in _uploads.items() if u["user_id"] == user["id"]), key=lambda x: x[1]["touched"]
    )
    now = time.time()
    while len(mine) >= _MAX_OPEN_UPLOADS_PER_USER and not mine[0][1]["writers"] and now - mine[0][1]["touched"] > 60:
        old_id, old_up = mine.pop(0)
        _uploads.pop(old_id, None)
        old_up["closed"] = True
        _safe_remove(old_up["path"])
        _safe_remove(_upload_meta_path(old_id))
        if old_up.get("direct"):
            threading.Thread(target=book_store.abort_direct_upload, args=(old_up["direct"]["key"], old_up["direct"]["mpu"]), daemon=True).start()
    if len(mine) >= _MAX_OPEN_UPLOADS_PER_USER:
        raise ApiError(status_code=429, detail="You already have uploads in progress. Wait for them to finish.")

    upload_id = uuid.uuid4().hex
    path = os.path.join(_UPLOAD_PARTS_DIR, f"{upload_id}.part")
    direct = None
    if body.get("direct") and book_store.enabled():
        # Straight to the bucket: the phone PUTs the parts there itself.
        try:
            direct = await asyncio.to_thread(book_store.start_direct_upload, upload_id, size)
        except Exception:
            logger.exception("Couldn't start a direct-to-bucket upload; using the server instead")
            direct = None
    if direct is None:
        # Reserve the full size up front, so every chunk can be written at its
        # own offset in any order.
        with open(path, "wb") as f:
            f.truncate(size)

    _uploads[upload_id] = {
        "user_id": user["id"], "path": path, "size": size, "title": title, "target": target,
        "specialty": specialty, "series": series, "volume": volume, "received": set(), "touched": time.time(), "started": time.time(),
        "chunks": -(-size // UPLOAD_CHUNK_BYTES), "chunk_size": UPLOAD_CHUNK_BYTES, "dest_dir": dest_dir, "filename": filename,
        "writers": 0, "closed": False,
    }
    if direct:
        _uploads[upload_id]["direct"] = {"key": direct["key"], "mpu": direct["mpu"]}
        _uploads[upload_id]["chunks"] = len(direct["urls"])
    await asyncio.to_thread(_save_upload_meta, upload_id, _uploads[upload_id])
    if direct:
        return JSONResponse({"upload_id": upload_id, "mode": "direct", "part_size": direct["part_size"], "urls": direct["urls"]})
    return JSONResponse({"upload_id": upload_id, "chunk_size": UPLOAD_CHUNK_BYTES, "chunks": _uploads[upload_id]["chunks"]})


def _owned_upload(request: Request, user_id: int) -> tuple[str, dict]:
    upload_id = request.path_params["upload_id"]
    up = _uploads.get(upload_id) or _load_upload(upload_id)
    if up is None or up["user_id"] != user_id:
        raise ApiError(status_code=404, detail="This upload expired. Please start it again.")
    return upload_id, up


async def upload_chunk(request: Request):
    user = require_user(request)
    _expire_uploads()
    _, up = _owned_upload(request, user["id"])
    try:
        index = int(request.query_params.get("index", ""))
    except ValueError:
        raise ApiError(status_code=400, detail="Invalid chunk index.")
    if not (0 <= index < up["chunks"]):
        raise ApiError(status_code=400, detail="Invalid chunk index.")

    # Each upload keeps the part size it started with: one begun before a
    # deploy that changed the size (2 MB, before chunk_size was stored) must
    # still be assembled with its own.
    part = up.get("chunk_size") or 2 * 1024 * 1024
    offset = index * part
    expected = min(part, up["size"] - offset)
    written = 0
    buf = bytearray()

    async def write(data: bytes) -> None:
        # Checked before every write: once "finish" has closed the upload
        # (and is checking or moving the file), nothing more may land in it.
        if up["closed"]:
            raise ApiError(status_code=409, detail="This upload is already finished.")
        await asyncio.to_thread(os.pwrite, fd, data, offset + written)

    if up["closed"]:
        raise ApiError(status_code=409, detail="This upload is already finished.")
    up["writers"] += 1
    fd = os.open(up["path"], os.O_WRONLY)
    try:
        # Network pieces arrive in ~64 KB bits; they're gathered into 1 MB
        # writes so the disk isn't hit (and a thread hop isn't paid) per bit.
        async for piece in request.stream():
            if not piece:
                continue
            if written + len(buf) + len(piece) > expected:
                raise ApiError(status_code=400, detail="Chunk is larger than expected.")
            buf += piece
            if len(buf) >= _WRITE_BUFFER_BYTES:
                await write(bytes(buf))
                written += len(buf)
                buf.clear()
        if buf:
            await write(bytes(buf))
            written += len(buf)
    finally:
        os.close(fd)
        up["writers"] -= 1
    if written != expected:
        # Connection cut mid-chunk: the client retries this one chunk.
        raise ApiError(status_code=400, detail="Chunk incomplete -- please retry.")
    up["received"].add(index)
    up["touched"] = time.time()
    await asyncio.to_thread(_save_upload_meta, request.path_params["upload_id"], up)
    return JSONResponse({"ok": True, "received": len(up["received"])})


async def upload_finish(request: Request):
    user = require_user(request)
    upload_id, up = _owned_upload(request, user["id"])
    missing = up["chunks"] - len(up["received"])
    if missing:
        raise ApiError(status_code=409, detail=f"{missing} part(s) of the file are still missing. Please retry.")
    if up["writers"]:
        raise ApiError(status_code=409, detail="Part of the file is still arriving. Please retry in a moment.")
    # Closed before the first await: no chunk can be written after this, so
    # the file that is checked is exactly the file that is kept.
    up["closed"] = True
    _uploads.pop(upload_id, None)
    _safe_remove(_upload_meta_path(upload_id))
    return await _accept_upload(user, up)


async def upload_complete_direct(request: Request):
    """The phone sent every part to the bucket: join them, fetch the file once, and check it like any upload."""
    user = require_user(request)
    upload_id, up = _owned_upload(request, user["id"])
    direct = up.get("direct")
    if not direct:
        raise ApiError(status_code=400, detail="This upload goes through the server.")
    body = await _json_body(request)
    raw = body.get("parts")
    if not isinstance(raw, list) or len(raw) != up["chunks"]:
        raise ApiError(status_code=409, detail="Some parts of the file are missing. Please retry.")
    parts = []
    for p in raw:
        n, etag = (p or {}).get("n"), (p or {}).get("etag")
        if not isinstance(n, int) or isinstance(n, bool) or not (1 <= n <= up["chunks"]) or not isinstance(etag, str) or len(etag) > 200:
            raise ApiError(status_code=400, detail="Invalid upload parts.")
        parts.append({"n": n, "etag": etag})
    if len({p["n"] for p in parts}) != up["chunks"]:
        raise ApiError(status_code=409, detail="Some parts of the file are missing. Please retry.")
    if up["closed"]:
        raise ApiError(status_code=409, detail="This upload is already finished.")
    up["closed"] = True
    try:
        await asyncio.to_thread(book_store.complete_direct_upload, direct["key"], direct["mpu"], parts, up["path"], up["size"])
    except book_store.UploadSizeMismatch:
        logger.warning("Direct upload %s refused: size differs from what was declared", upload_id)
        _uploads.pop(upload_id, None)
        _safe_remove(_upload_meta_path(upload_id))
        raise ApiError(status_code=400, detail="The file arrived incomplete. Please upload it again.")
    except Exception:
        logger.exception("Completing direct upload %s failed", upload_id)
        up["closed"] = False
        raise ApiError(status_code=502, detail="Couldn't put the file together. Please try again.")
    _uploads.pop(upload_id, None)
    _safe_remove(_upload_meta_path(upload_id))
    # The joined copy under _incoming/ goes; the accepted book is stored under its own path.
    asyncio.get_running_loop().run_in_executor(None, book_store.delete_key, direct["key"])
    if os.path.getsize(up["path"]) != up["size"]:
        _safe_remove(up["path"])
        raise ApiError(status_code=400, detail="The file arrived incomplete. Please upload it again.")
    return await _accept_upload(user, up)


async def _accept_upload(user: dict, up: dict):
    """Check a fully received upload and put it in the library (or the specialty library)."""
    try:
        actual = os.path.getsize(up["path"])
    except OSError:
        actual = up["size"]
    max_bytes = _upload_limit(user["id"])
    if max(actual, up["size"]) > max_bytes:   # checked again on the assembled file (a website guest's lower cap)
        _safe_remove(up["path"])
        raise ApiError(status_code=413, detail=f"That file is over the {max_bytes // 1024 // 1024}MB limit.")
    secs = max(0.001, time.time() - up["started"])
    logger.info(
        "Upload by %s: %.1f MB in %.0f s (%.2f MB/s, %d parts)",
        user["id"], up["size"] / 2**20, secs, up["size"] / 2**20 / secs, up["chunks"],
    )

    try:
        page_count = await asyncio.to_thread(open_check, up["path"])
    except ChapterDetectionError as e:
        _safe_remove(up["path"])
        raise ApiError(status_code=400, detail=str(e))
    if page_count > MAX_SHELF_UPLOAD_PAGES:
        _safe_remove(up["path"])
        raise ApiError(status_code=400, detail=f"This PDF has {page_count} pages, over the {MAX_SHELF_UPLOAD_PAGES}-page limit.")

    # Medical books only (book_check.py): a customer's book is checked before
    # it reaches their shelf. The admin's own uploads aren't.
    if up["target"] == "shelf" and not subscriptions.is_admin(user["id"]):
        try:
            subscriptions.require_credits(user["id"])   # the check is an AI call: only while credits are left
        except subscriptions.QuotaExceeded as e:
            _safe_remove(up["path"])
            raise ApiError(status_code=402, detail=str(e))
        verdict = await asyncio.to_thread(book_check.check, up["path"], up["filename"], up["title"])
        if verdict["medical"] is False:
            try:
                record = await asyncio.to_thread(
                    book_check.set_aside, user["id"], up["path"], source="shelf", filename=up["filename"],
                    title=up["title"], verdict=verdict, series=up.get("series"), volume=up.get("volume"),
                )
            except Exception:
                logger.exception("Couldn't set a refused upload aside")
                _safe_remove(up["path"])
                raise ApiError(status_code=422, detail="Only medical books are allowed in Medical Toolkit.")
            raise ApiError(status_code=422, detail={
                "message": "Only medical books are allowed in Medical Toolkit.",
                "refused": True,
                "appeal_id": record["id"],
                "title": up["title"],
                "reason": verdict.get("reason") or "",
            })

    # Checked: now it moves into the library (same volume, so a rename).
    try:
        os.makedirs(up["dest_dir"], exist_ok=True)
        final_path = unique_path(os.path.join(up["dest_dir"], up["filename"]))
        await asyncio.to_thread(shutil.move, up["path"], final_path)
    except OSError:
        logger.exception("Couldn't move a finished upload into place")
        _safe_remove(up["path"])
        raise ApiError(status_code=500, detail="Couldn't save the file. Please try again.")
    up["path"] = final_path

    if up["target"] == "shared":
        try:
            _panel_lock_check(user)   # the lock went on while the file was uploading
        except ApiError:
            _safe_remove(up["path"])
            raise
        try:
            book_id = shared_library.add_book(
                up["specialty"], up["title"], up["path"], page_count, added_by=user["id"],
                series=up.get("series"), volume=up.get("volume"),
            )
            book_store.upload_async(up["path"])  # the lasting copy, in the bucket
        except shared_library.SharedLibraryError as e:
            _safe_remove(up["path"])
            raise _shared_error(e)
        _start_shared_index(book_id)
        return JSONResponse({"book_id": book_id, "specialties": _shared_catalog()})

    # No await between this check and add_book, so two uploads finishing
    # together can't both squeeze past the free shelf limit.
    try:
        subscriptions.check_shelf_capacity(user["id"], library.count_toward_shelf_limit(user["id"]))
    except subscriptions.ShelfLimitReached as e:
        _safe_remove(up["path"])
        raise ApiError(status_code=402, detail=str(e))
    book_id = library.add_book(
        user["id"], up["title"], up["path"], page_count, source="shelf",
        series=up.get("series"), volume=up.get("volume"),
    )
    book_store.upload_async(up["path"])  # the lasting copy, in the bucket
    return JSONResponse(_public_book(user["id"], book_id, library.get_book(user["id"], book_id)))


def _read_app_version() -> int:
    """The app.js?v=N cache-buster in index.html -- bumped on every front-end change."""
    try:
        with open(os.path.join(_WEBAPP_DIR, "index.html"), encoding="utf-8") as f:
            m = re.search(r"app\.js\?v=(\d+)", f.read())
        return int(m.group(1)) if m else 0
    except OSError:
        return 0


async def app_version(request: Request):
    """
    Lets an already-open mini app notice that a newer version was deployed.
    Telegram keeps a mini app's page alive between opens, so without this a
    user can keep running yesterday's code for hours -- which is exactly
    how a fixed uploader went untested: every attempt still used the old one.
    """
    return JSONResponse({"version": _read_app_version()})


async def upload_cancel(request: Request):
    user = require_user(request)
    upload_id, up = _owned_upload(request, user["id"])
    _uploads.pop(upload_id, None)
    up["closed"] = True
    _safe_remove(up["path"])
    _safe_remove(_upload_meta_path(upload_id))
    if up.get("direct"):
        asyncio.get_running_loop().run_in_executor(None, book_store.abort_direct_upload, up["direct"]["key"], up["direct"]["mpu"])
    return JSONResponse({"cancelled": True})


# ---------------------------------------------------------------------------
# Book covers (page 1 as an image) and renaming shared books
# ---------------------------------------------------------------------------

async def _cover_response(book_id: str, pdf_path: str, request: Request):
    size = request.query_params.get("size", "thumb")
    if size not in ("thumb", "full"):
        raise ApiError(status_code=400, detail="size must be thumb or full.")
    try:
        path = await asyncio.to_thread(covers.get_cover, book_id, pdf_path, size)
    except covers.CoverError as e:
        raise ApiError(status_code=404, detail=str(e))
    # Covers never change for a given book id, so the browser may keep them.
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


async def book_cover(request: Request):
    user = require_user(request)
    book_id = request.path_params["book_id"]
    if shared_library.is_shared_id(book_id):
        return await shared_book_cover(request)  # a specialty book's cover shows even while the book is locked
    book = _book_or_404(user["id"], book_id)
    return await _cover_response(book_id, book["pdf_path"], request)


async def shared_book_cover(request: Request):
    require_user(request)  # any signed-in user may see a shared book's cover -- see covers.py
    book_id = request.path_params["book_id"]
    book = shared_library.get_book(book_id) if shared_library.is_shared_id(book_id) else None
    if book is None:
        raise ApiError(status_code=404, detail="Book not found.")
    return await _cover_response(book_id, book["pdf_path"], request)


async def shared_rename(request: Request):
    _require_admin(request)
    body = await _json_body(request)
    try:
        title = shared_library.rename_book(request.path_params["book_id"], body.get("title"))
    except shared_library.SharedLibraryError as e:
        raise _shared_error(e)
    return JSONResponse({"title": title, "specialties": _shared_catalog()})


async def shared_set_volume(request: Request):
    """
    Admin: make a specialty book one volume of a multi-volume book -- e.g. a
    book uploaded as a single file before volumes existed becomes Volume 1,
    so its other volumes can be added under the same title.
    """
    _require_admin(request)
    body = await _json_body(request)
    book_id = request.path_params["book_id"]
    if shared_library.get_book(book_id) is None:
        raise ApiError(status_code=404, detail="That book no longer exists.")
    series, volume = library.volume_fields(body.get("series"), body.get("volume"))
    if not series:
        raise ApiError(status_code=400, detail="Give the book's title and a volume number from 1 to 99.")
    clash = next(
        (b for bid, b in shared_library.list_books().items()
         if bid != book_id and (b.get("series") or "").lower() == series.lower() and b.get("volume") == volume),
        None,
    )
    if clash:
        raise ApiError(status_code=409, detail=f"Volume {volume} of that book is already in the library.")
    shared_library.set_volume(book_id, series, volume, library.volume_title(series, volume))
    return JSONResponse({"book_id": book_id, "specialties": _shared_catalog()})


async def bug_report(request: Request):
    """The bug button: a description, up to two screenshots and where it happened, to every admin."""
    import bug_reports

    user = require_user(request)
    form = await request.form(max_files=2, max_fields=10)
    text = str(form.get("text") or "")
    try:
        context = json.loads(str(form.get("context") or "{}"))
    except json.JSONDecodeError:
        context = {}
    images = []
    for key in ("screenshot", "capture"):
        f = form.get(key)
        if f is not None and hasattr(f, "read"):
            data = await f.read()
            if data:
                images.append((data, (f.content_type or "").split(";")[0].strip().lower()))
    username = user.get("username") or accounts.username_for(user["id"])
    who = f"{username} (account)" if username else f"Telegram user {_person_id(user)}"
    if subscriptions.is_admin(user["id"]):
        who += " [admin]"
    try:
        report = await asyncio.to_thread(bug_reports.save, user["id"], who, text, context, images)
    except bug_reports.BugReportError as e:
        raise ApiError(status_code=400, detail=str(e))
    task = asyncio.create_task(_send_bug_report(report))
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return JSONResponse({"ok": True, "id": report["id"]})


async def _send_bug_report(report: dict) -> None:
    import bug_reports
    from aiogram.types import FSInputFile, InputMediaPhoto

    text = bug_reports.caption(report)
    for admin_id in ADMIN_USER_IDS:
        try:
            imgs = report.get("images") or []
            if len(imgs) >= 2:
                await tg_bot.send_media_group(admin_id, [
                    InputMediaPhoto(media=FSInputFile(imgs[0]), caption=text[:1024]),
                    InputMediaPhoto(media=FSInputFile(imgs[1])),
                ])
            elif imgs:
                await tg_bot.send_photo(admin_id, FSInputFile(imgs[0]), caption=text[:1024])
            if not imgs or len(text) > 1024:
                await tg_bot.send_message(admin_id, text[:4000])
        except Exception:
            logger.exception("Couldn't send bug report %s to admin %s", report.get("id"), admin_id)


async def upload_appeal(request: Request):
    """The customer thinks a refused book is medical after all: it goes to the admins (appeal_flow)."""
    user = require_user(request)
    body = await _json_body(request)
    try:
        record = book_check.appeal(user["id"], str(body.get("appeal_id") or ""), _text(body, "note", 500))
    except book_check.AppealError as e:
        raise ApiError(status_code=400, detail=str(e))
    import appeal_flow  # imports the bot; only needed here

    task = asyncio.create_task(appeal_flow.notify_admins(record))
    _background_tasks.add(task)  # a task nothing references can be garbage-collected mid-run
    task.add_done_callback(_background_tasks.discard)
    return JSONResponse({"ok": True})


_background_tasks: set = set()


async def suggest_book(request: Request):
    """A customer suggests a book for a specialty library; it's saved and sent to every admin."""
    user = require_user(request)
    body = await _json_body(request)
    username = user.get("username")
    who = f"@{username}" if username else f"id {_person_id(user)}"
    specialty = body.get("specialty") if isinstance(body.get("specialty"), str) else None
    try:
        item = shared_library.add_suggestion(user["id"], who, specialty, body.get("title"), body.get("note"))
    except shared_library.SharedLibraryError as e:
        raise ApiError(status_code=400, detail=str(e))
    text = (
        f"💡 Book suggestion from {who}"
        + (f" for {item['specialty']}" if item["specialty"] else "")
        + f":\n\n📖 {item['title']}"
        + (f"\n📝 {item['note']}" if item["note"] else "")
        + f"\n\nReply: /replyuser {_person_id(user)} <message>"
    )
    for admin_id in ADMIN_USER_IDS:
        try:
            await tg_bot.send_message(chat_id=admin_id, text=text)
        except TelegramAPIError:
            logger.exception("Couldn't forward a book suggestion to admin %s", admin_id)
    return JSONResponse({"sent": True})


_FEEDBACK_KINDS = {"suggestion": "💡 Suggestion", "feedback": "💬 Feedback", "other": "✉️ Message"}
_feedback_times: dict[int, list[float]] = {}


async def send_feedback(request: Request):
    """A customer's feedback or suggestion: kept in a file and sent to every admin."""
    user = require_user(request)
    body = await _json_body(request)
    text = _text(body, "text", 2000)
    if len(text) < 3:
        raise ApiError(status_code=400, detail="Write your feedback or suggestion first.")
    now = time.time()
    recent = [t for t in _feedback_times.get(user["id"], []) if now - t < 3600]
    if len(recent) >= 10:
        raise ApiError(status_code=429, detail="That's a lot of messages in one hour. Please try again later.")
    _feedback_times[user["id"]] = recent + [now]
    kind = body.get("kind") if body.get("kind") in _FEEDBACK_KINDS else "feedback"
    username = user.get("username")
    who = f"@{username}" if username else f"id {_person_id(user)}"
    try:
        path = os.path.join(STORAGE_DIR, "_feedback.jsonl")
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": now, "user_id": user["id"], "who": who, "kind": kind, "text": text}, ensure_ascii=False) + "\n")
    except OSError:
        logger.exception("Couldn't save feedback from %s", who)
    message = f"{_FEEDBACK_KINDS[kind]} from {who}:\n\n{text}\n\nReply: /replyuser {_person_id(user)} <message>"
    delivered = False
    for admin_id in ADMIN_USER_IDS:
        try:
            await tg_bot.send_message(chat_id=admin_id, text=message)
            delivered = True
        except TelegramAPIError:
            logger.exception("Couldn't forward feedback to admin %s", admin_id)
    if not delivered:
        raise ApiError(status_code=502, detail="Couldn't send your message just now. Please try again.")
    return JSONResponse({"sent": True})


# ---------------------------------------------------------------------------
# Saved Ask topics: list, reopen, delete, export as PDF
# ---------------------------------------------------------------------------

async def ask_topics(request: Request):
    user = require_user(request)
    kind = request.query_params.get("kind") or "books"
    if kind not in ask_sessions.KINDS:
        raise ApiError(status_code=400, detail="Unknown topic kind.")
    return JSONResponse({"topics": ask_sessions.list_topics(user["id"], kind)})


def _topic_or_404(user_id: int, topic_id: str) -> dict:
    topic = ask_sessions.get_topic(user_id, topic_id) if ask_sessions.valid_id(topic_id) else None
    if topic is None:
        raise ApiError(status_code=404, detail="That saved topic wasn't found.")
    return topic


async def ask_topic(request: Request):
    user = require_user(request)
    topic = _topic_or_404(user["id"], request.path_params["topic_id"])
    for turn in topic.get("turns") or []:
        data = turn.get("data")
        if isinstance(data, dict) and data.get("engine") == "label-db" and "cards" not in data:
            # A saved interaction check holds its drugs only; the cards come from the database.
            try:
                full = await asyncio.to_thread(interaction_db.check, data.get("drugs") or [])
                full.pop("markdown", None)
                turn["data"] = full
            except Exception:
                turn.pop("data", None)  # the saved text is still shown
    return JSONResponse(topic)


async def ask_topic_delete(request: Request):
    user = require_user(request)
    if not ask_sessions.delete_topic(user["id"], request.path_params["topic_id"]):
        raise ApiError(status_code=404, detail="That saved topic wasn't found.")
    return JSONResponse({"deleted": True})


def _qa_text(turns: list[dict]) -> str:
    """The exported body: every question, its answer, and its sources (book + page)."""
    blocks = []
    for i, t in enumerate(turns, 1):
        lines = [f"## Q{i}: {t['q']}", "", t["a"]]
        if t.get("sources"):
            lines += ["", "**Sources**"]
            for s in t["sources"]:
                if s.get("url"):
                    where = f"{s.get('title')}, {s['url']}"
                else:
                    where = f"{s.get('title')}, p.{s.get('page')}" if s.get("title") else f"p.{s.get('page')}"
                lines.append(f"[{s.get('n')}] {where} — {s.get('text', '')}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


async def ask_export(request: Request):
    """
    Sends an Ask-tab answer -- one turn, or a whole saved topic -- to the
    user's chat as a PDF (the in-app WebView can't save files itself; see
    export_answer_pdf).
    """
    user = require_user(request)
    body = await _json_body(request)
    topic = _topic_or_404(user["id"], body.get("topic_id"))
    turns = topic.get("turns", [])
    index = body.get("turn")
    if index is not None:
        if not isinstance(index, int) or isinstance(index, bool) or not (0 <= index < len(turns)):
            raise ApiError(status_code=400, detail="Invalid answer number.")
        turns = [turns[index]]
    if not turns:
        raise ApiError(status_code=400, detail="Nothing to export yet.")

    title = topic.get("title") or "Ask your books"
    try:
        pdf_bytes = await asyncio.to_thread(pdf_export.generate_text_pdf, title, _qa_text(turns))
    except Exception:
        logger.exception("Ask topic PDF export failed")
        raise ApiError(status_code=500, detail="Couldn't build the PDF. Please try again.")
    return await _deliver_file(request, user, pdf_bytes, safe_pdf_filename(f"{title[:60]} - Answers"), f"📄 {'Answer' if len(turns) == 1 else f'{len(turns)} answers'} -- {title[:80]}")


# ---------------------------------------------------------------------
# 🌐 Web sources (admin): a server-side browser to log in to a website,
# then where the bot should search it (web_sources.py)
# ---------------------------------------------------------------------

def _require_web_admin(request: Request) -> dict:
    if not web_sources.ENABLED:
        raise ApiError(status_code=404, detail="Not found.")
    user = require_user(request)
    if not subscriptions.is_admin(user["id"]):
        raise ApiError(status_code=403, detail="Only the admin can manage web sources.")
    _panel_lock_check(user)
    return user


async def _web_call(coro):
    try:
        return await coro
    except web_sources.WebSourceError as e:
        raise ApiError(status_code=400, detail=str(e))
    except asyncio.TimeoutError:
        raise ApiError(status_code=504, detail="The website took too long to answer.")
    except Exception:
        logger.exception("Web source action failed")
        raise ApiError(status_code=500, detail="The browser had a problem. Please try again.")


def _web_site_id(request: Request) -> str:
    site_id = request.path_params["site_id"]
    if web_sources.get_site(site_id) is None:
        raise ApiError(status_code=404, detail="That website isn't saved anymore.")
    return site_id


async def web_sites(request: Request):
    _require_web_admin(request)
    return JSONResponse({"sites": web_sources.list_sites(), "live": web_sources.live_info()})


async def web_browser_open(request: Request):
    _require_web_admin(request)
    body = await _json_body(request)
    site_id = body.get("site_id")
    url = body.get("url")
    if site_id:
        site = web_sources.get_site(site_id)
        if site is None:
            raise ApiError(status_code=404, detail="That website isn't saved anymore.")
        url = url or site["start_url"]
    return JSONResponse(await _web_call(web_sources.live_start(url or "", site_id or None)))


async def web_browser_frame(request: Request):
    _require_web_admin(request)
    return JSONResponse(await _web_call(web_sources.live_frame()))


async def web_browser_action(request: Request):
    _require_web_admin(request)
    body = await _json_body(request)
    return JSONResponse(await _web_call(web_sources.live_action(body)))


async def web_browser_save(request: Request):
    _require_web_admin(request)
    body = await _json_body(request)
    name = body.get("name") if isinstance(body.get("name"), str) else None
    site = await _web_call(web_sources.live_save(name, keep_steps=body.get("keep_steps", True) is not False))
    return JSONResponse({"site": site})


async def web_browser_close(request: Request):
    _require_web_admin(request)
    await web_sources.live_close()
    return JSONResponse({"closed": True})


async def web_site_update(request: Request):
    _require_web_admin(request)
    site_id = _web_site_id(request)
    body = await _json_body(request)
    fields = {k: body[k] for k in ("name", "search_url", "link_pattern", "max_results", "enabled") if k in body}
    try:
        return JSONResponse({"site": web_sources.update_site(site_id, fields)})
    except web_sources.WebSourceError as e:
        raise ApiError(status_code=400, detail=str(e))


async def web_site_delete(request: Request):
    _require_web_admin(request)
    site_id = _web_site_id(request)
    try:
        web_sources.delete_site(site_id)
    except web_sources.WebSourceError as e:
        raise ApiError(status_code=400, detail=str(e))
    return JSONResponse({"deleted": True})


async def web_site_relogin(request: Request):
    _require_web_admin(request)
    site_id = _web_site_id(request)
    await _web_call(asyncio.wait_for(web_sources.relogin(site_id), timeout=90))
    return JSONResponse({"site": next(s for s in web_sources.list_sites() if s["site_id"] == site_id)})


async def web_site_test(request: Request):
    """Run a search the way Ask your books will, and show what came back."""
    _require_web_admin(request)
    site_id = _web_site_id(request)
    body = await _json_body(request)
    query = _text(body, "query", 200)[:200]
    if not query:
        raise ApiError(status_code=400, detail="Type something to search for.")
    results = await _web_call(asyncio.wait_for(web_sources.search(site_id, query), timeout=90))
    return JSONResponse({
        "results": [
            {"title": r["title"], "url": r["url"], "chars": len(r["text"]), "preview": r["text"][:400]}
            for r in results
        ]
    })


async def backfill_shared_chapters() -> None:
    """
    Divide every indexed specialty book that has no chapters yet -- books
    uploaded before division became automatic. Runs once at startup, one
    book at a time; a book that fails is simply left for next time.
    """
    try:
        await asyncio.to_thread(sample_book.ensure)   # the free trial's book: added once, indexed right below
    except Exception:
        logger.exception("Couldn't add the sample book")
    # A specialty book whose indexing was cut off by a restart (every
    # deploy is one) starts again by itself, instead of sitting at "Not
    # ready yet" until the admin taps Retry. One that failed keeps its error.
    for book_id, book in list(shared_library.list_books().items()):
        if not book.get("qa_indexed") and not book.get("index_error"):
            logger.info("Resuming the indexing of specialty book %s after a restart", book_id)
            _start_shared_index(book_id)
    for book_id, book in list(shared_library.list_books().items()):
        if not book.get("qa_indexed") or book.get("chapters"):
            continue
        if (get_job(book_id, "index") or {}).get("status") == "running":
            continue  # the index job divides it itself when it finishes
        try:
            chapters = await asyncio.wait_for(
                asyncio.to_thread(detect_chapters_cached, book["pdf_path"]),
                timeout=scaled_timeout(CHAPTER_DIVISION_TIMEOUT_SECONDS, book.get("page_count") or 0),
            )
            shared_library.set_chapters(book_id, compute_chapter_ranges(chapters, book.get("page_count") or 1))
            logger.info("Divided specialty book %s into %d chapters", book_id, len(chapters))
        except Exception:
            logger.exception("Couldn't divide specialty book %s into chapters (will retry next start)", book_id)
    logger.info("The free trial's sample book is %s", "ready" if sample_book.ready() else "not ready yet")
    try:
        await answer_trial.run_once()   # the before-and-after test of the answers from books, once per version
    except Exception:
        logger.exception("The answer trial failed")


# ---------------------------------------------------------------------------
# Accounts (accounts.py): log in / guest mode, and the admin's account list
# with each account's activity log.
# ---------------------------------------------------------------------------

def _access_details(uid: int, admin: bool, username: str | None) -> dict:
    """
    What the profile sheet shows: the kind of access, how long it lasts and
    until when. {kind, label, until (ts|None), start (ts|None), days (int|None)}.
    """
    if admin:
        return {"kind": "admin", "label": "Admin: full access", "until": None, "start": None, "days": None}
    acct = accounts.account(username) if username else None
    if acct and (acct.get("access") or "full") == "full":
        label = subscriptions.tier_label(accounts.clean_tier(acct.get("tier")))
        return {"kind": "account", "label": f"{label} plan",
                "until": acct.get("expires_at"), "start": acct.get("access_start") or acct.get("created"),
                "days": acct.get("access_days")}
    payer = int(acct["paid_by"]) if acct and acct.get("paid_by") else uid
    sub = subscriptions.get_status(payer)
    until = sub.get("premium_until") if sub.get("plan") == "premium" else None
    if until and until > time.time():
        label = subscriptions.tier_label(subscriptions.clean_tier(sub.get("premium_tier")))
        if acct and acct.get("access") == "free":
            return {"kind": "premium", "label": f"Free {label} trial", "until": until, "start": None, "days": None}
        return {"kind": "premium", "label": f"{label} plan", "until": until, "start": None, "days": None}
    if acct and acct.get("access") == "free":
        return {"kind": "free", "label": "Free account", "until": None, "start": None, "days": None}
    if acct:
        return {"kind": "expired", "label": "Your plan has ended", "until": until, "start": None, "days": None}
    return {"kind": "guest", "label": "Guest: free daily limits", "until": None, "start": None, "days": None}


def _current_specialty(uid: int) -> str | None:
    """The saved specialty, as the library spells it now (or None if it was removed)."""
    saved = subscriptions.get_specialty(uid)
    if not saved:
        return None
    return next((n for n in shared_library.list_specialties() if n.lower() == saved.lower()), None)


async def set_my_language(request: Request):
    """Profile: the language for AI answers and the bot's messages (the same setting as the bot's)."""
    user = require_user(request)
    body = await _json_body(request)
    lang = str(body.get("language") or "")
    if lang not in language_mod.SUPPORTED_LANGUAGES:
        raise ApiError(status_code=400, detail="That language isn't offered.")
    await asyncio.to_thread(subscriptions.set_language, user["id"], lang)
    if lang != "English":
        import ui_text  # the bot's fixed messages in that language, made ahead of use

        task = asyncio.create_task(asyncio.to_thread(ui_text.warm_all_messages, lang))
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)
    return JSONResponse({"language": lang})


async def admin_accounts_find_password(request: Request):
    """Which account(s) use this password: each stored hash is checked (see accounts.find_by_password)."""
    _require_admin(request)
    body = await _json_body(request)
    names = await asyncio.to_thread(accounts.find_by_password, str(body.get("password") or "")[:200])
    return JSONResponse({"usernames": names})


async def set_my_specialty(request: Request):
    """Profile: choose your specialty (or none). The specialty book lists open on it by default."""
    user = require_user(request)
    body = await _json_body(request)
    raw = str(body.get("specialty") or "").strip()
    if raw:
        match = next((n for n in shared_library.list_specialties() if n.lower() == raw.lower()), None)
        if match is None:
            raise ApiError(status_code=400, detail="That specialty isn't in the library.")
        raw = match
    await asyncio.to_thread(subscriptions.set_specialty, user["id"], raw or None)
    return JSONResponse({"specialty": raw or None})


async def me_endpoint(request: Request):
    user = require_user(request)
    uid = user["id"]
    tg_id = user.get("tg_id")
    if tg_id and not user.get("web"):
        # 🎁 the app's first call: the funnel's "started", a waiting iMD bonus, the free trial (promos.py); their
        # messages go to the chat in the background
        import promos
        texts = await asyncio.to_thread(promos.on_visit, tg_id, False, _client_ip(request))
        if texts:
            task = asyncio.create_task(_send_texts(int(tg_id), texts))
            _background_tasks.add(task)
            task.add_done_callback(_background_tasks.discard)
    web_promo = {}
    if user.get("guest"):
        # 🎁 a website guest: its free trial starts (once per guest and per network), or its end is shown (once)
        import promos
        web_promo = await asyncio.to_thread(promos.on_web_visit, uid, _client_ip(request))
    username = user.get("username") or accounts.username_for(uid)
    admin = subscriptions.is_admin(uid)
    full = has_full_access(uid)
    if admin:
        tier = "admin"
    elif username:
        tier = "account" if full else "expired"  # a paid account whose Premium has ended
    else:
        tier = "premium" if full else "guest"
    out = {"tier": tier, "username": username, "is_admin": admin, "voice_cases": case_voice.state(admin), "full_access": full,
           "library_access": subscriptions.library_access(uid),   # the specialty books: a plan, not a guest or the trial
           "sample_book": sample_book.for_user(uid),              # the one book the free trial may open (sample_book.py)
           "trial_ended": not full and bool((subscriptions.get_status(uid).get("trial") or {}).get("started_at")),
           "free_account": bool(username) and (accounts.account(username) or {}).get("access") == "free",
           "email": (accounts.account(username) or {}).get("email") if username else None,
           # My account: the owner's own login is only changed in Users
           "can_change": bool(username) and not admin and not accounts.is_admin_account(username) and signup.options()["email"],
           "web": bool(user.get("web")), "web_guest": bool(user.get("guest")),
           "shop_url": panel_link.shop_url(),
           "access": _access_details(uid, admin, username),
           "specialty": _current_specialty(uid), "specialties": shared_library.list_specialties(),
           "language": subscriptions.get_language(uid), "languages": list(language_mod.SUPPORTED_LANGUAGES),
           "account_sellers": list(subscriptions.ACCOUNT_SELLERS),
           "sales_bot": {"username": SALES_BOT_USERNAME, "name": SALES_BOT_NAME}}
    if tg_id and uid == tg_id and not admin:
        import promos
        out["promo"] = await asyncio.to_thread(promos.promo_info, tg_id)   # 🎁 the banner: free Basic, days left
    elif username and not tg_id and out["access"]["kind"] == "premium":
        import promos
        out["promo"] = await asyncio.to_thread(promos.promo_info, uid)      # 🎁 a free account's rest of the trial
    elif user.get("guest"):
        import promos
        out["promo"] = await asyncio.to_thread(promos.promo_info, uid)      # 🎁 a website guest's trial banner
        if web_promo.get("start"):
            out["promo_message"] = web_promo["start"]
        if web_promo.get("end"):
            out["promo_ended"] = web_promo["end"]                              # the app shows it with the plans
    elif not tg_id and tier in ("guest", "expired") and not admin:
        import funnel
        funnel.record(uid, "started")   # 📊 a website guest or an ended account
    summary = subscriptions.usage_summary(uid)
    out["plan"] = {k: summary[k] for k in ("tier", "label", "credits", "usage", "limits", "periods", "features", "shelf_limit")}
    out["plans"] = subscriptions.tier_catalog()
    out["credit_packs"] = CREDIT_PACKS
    if not full:
        q_limit = summary["limits"].get("questions") or 0
        out["guest"] = {
            "questions_left": max(0, q_limit - summary["usage"].get("questions", 0)),
            "questions_per_day": q_limit,
            "interactions_per_week": summary["limits"].get("interactions"),   # None: no limit
        }
    return JSONResponse(out)


async def _send_texts(chat_id: int, texts: list) -> None:
    from bot_instance import bot as tg_bot
    for text in texts:
        try:
            await tg_bot.send_message(chat_id=chat_id, text=text)
        except Exception as exc:
            logger.warning("promo message to %s not sent (%s)", chat_id, exc.__class__.__name__)


def _client_ip(request: Request) -> str:
    # The address the hosting proxy saw. The left of X-Forwarded-For is
    # whatever the caller typed, so a guesser could give every attempt a new
    # "address" and never hit the limit: take the proxy's own header, else
    # the last (proxy-added) hop.
    # An IPv6 address counts as its network (promos.network): one phone or home has billions of them.
    real = request.headers.get("x-real-ip", "").strip()
    fwd = request.headers.get("x-forwarded-for", "")
    import promos
    return promos.network(real or (fwd.split(",")[-1].strip() if fwd else "") or (request.client.host if request.client else "?"))


async def web_login_endpoint(request: Request):
    """The website / Android app: username + password -> a session token for the Authorization header."""
    body = await _json_body(request)
    try:
        token, name = await asyncio.to_thread(
            accounts.web_login, body.get("username"), body.get("password"), _client_ip(request),
            request.headers.get("user-agent", ""),
        )
    except accounts.AccountError as e:
        raise ApiError(status_code=400, detail=str(e))
    gid = web_guest.read_cookie(request.cookies.get(web_guest.COOKIE_NAME, ""))
    if gid is not None:
        # 🎁 a guest on its free trial logged in: the account replaces the trial (and a paid one is "bought")
        import promos
        try:
            acct = accounts.account(name) or {}
            paid = (acct.get("access") or "full") == "full" and (not acct.get("expires_at") or acct["expires_at"] > time.time())
            await asyncio.to_thread(promos.web_guest_left, gid, paid)
        except Exception:
            logger.exception("promo: after a website login")   # never fails the login
    response = JSONResponse({"token": token, "username": name})
    response.delete_cookie(**web_guest.cookie_settings())  # logged in: the guest visit (if any) is over
    return response


async def signin_options(request: Request):
    """The website's login screen: which ways to make a free account or sign in are set up (signup.py)."""
    return JSONResponse(signup.options())


async def password_signup(request: Request):
    """{username, password, email} -> {ticket, email}: a code was sent there; again with {ticket, code} -> {token,
    username, created}: a free account, made before buying a plan (site/checkout.js). Without the email key at once."""
    body = await _json_body(request)
    if "ticket" not in body and signup.options()["email"]:      # a page opened before it had a box for the code
        raise ApiError(status_code=400, detail="Please reload this page and try again.")
    try:
        return await _signed_in(request, signup.password_account, body.get("username"), body.get("password"), body.get("email"),
                                body.get("ticket"), body.get("code"))
    except (signup.SignupError, accounts.AccountError) as e:
        raise _signup_error(e)


async def _signed_in(request: Request, make, *args) -> JSONResponse:
    gid = web_guest.read_cookie(request.cookies.get(web_guest.COOKIE_NAME, ""))
    out = await asyncio.to_thread(make, *args, gid, _client_ip(request), request.headers.get("user-agent", ""))
    guest_moved = out.pop("guest_moved")
    response = JSONResponse(out)
    if guest_moved:
        response.delete_cookie(**web_guest.cookie_settings())  # the guest visit is over: its work is in the account
    return response


def _signup_error(e: Exception) -> ApiError:
    return ApiError(status_code=400, detail=str(e))


async def email_signin_start(request: Request):
    """{email} -> a 6-digit code is sent; {ticket} goes back with it."""
    body = await _json_body(request)
    try:
        return JSONResponse({"ticket": await asyncio.to_thread(signup.email_start, body.get("email"), _client_ip(request))})
    except signup.SignupError as e:
        raise _signup_error(e)


async def email_signin_finish(request: Request):
    """{ticket, code, choose: true} -> {token, username, created}, or for a new address {choose, email}: choose_login is next."""
    body = await _json_body(request)
    _can_choose(body)
    try:
        return await _signed_in(request, signup.sign_in, signup.email_check(body.get("ticket"), body.get("code")), "email")
    except (signup.SignupError, accounts.AccountError) as e:
        raise _signup_error(e)


def _can_choose(body: dict) -> None:
    """Pages opened before 24 Dec 2026 can't ask for a username and password; checked before the code is used up."""
    if body.get("choose") is not True:
        raise ApiError(status_code=400, detail="Please reload this page and try again.")


async def password_forgot(request: Request):
    """{who: username or email} -> {ticket, email}: a code went to the account's address; again with {ticket, code,
    password} -> {username}: the new password is set. Also inside Telegram."""
    body = await _json_body(request)
    try:
        if body.get("ticket"):
            out = await asyncio.to_thread(signup.reset_finish, body["ticket"], body.get("code"), body.get("password"))
            tg_id = None
            try:
                if request.headers.get("x-telegram-init-data"):
                    tg_id = int(validate_init_data(request.headers["x-telegram-init-data"])["id"])
            except AuthError:
                pass
            accounts.forget_wrong_tries(out["username"], _client_ip(request), tg_id)
            return JSONResponse(out)
        return JSONResponse(await asyncio.to_thread(signup.reset_start, body.get("who"), _client_ip(request)))
    except (signup.SignupError, accounts.AccountError) as e:
        raise _signup_error(e)


def _own_account(request: Request) -> tuple[dict, str]:
    """(user, username) of someone logged in to an account."""
    user = require_user(request)
    name = None if user.get("guest") else user.get("username") if user.get("web") else accounts.username_for(user["id"])
    if not name:
        raise ApiError(status_code=400, detail="Log in to an account first.")
    return user, name


async def account_change(request: Request):
    """The account screen's My account (signup.change_start / change_finish): {what: username|email|password, value,
    password} -> {ticket, email, step}: a code was sent; {ticket, code, password} -> {done, username, email}."""
    user, name = _own_account(request)
    body = await _json_body(request)
    ip = _client_ip(request)
    try:
        if body.get("ticket"):
            out = await asyncio.to_thread(signup.change_finish, name, body["ticket"], body.get("code"), body.get("password"), ip,
                                          _bearer_token(request) if user.get("web") else None,
                                          None if user.get("web") else user["tg_id"])
        else:
            out = await asyncio.to_thread(signup.change_start, name, body.get("what"), body.get("value"), body.get("password"), ip)
    except (signup.SignupError, accounts.AccountError) as e:
        raise _signup_error(e)
    return JSONResponse(out)


async def account_purchases(request: Request):
    """The plans and credits bought for this account; the shop adds what each was and its price. Without the shop: the
    order numbers and dates alone (partial)."""
    _, name = _own_account(request)
    mine = await asyncio.to_thread(accounts.purchases, name)
    details, partial = {}, False
    if mine:
        try:
            details = await checkout.purchases([(p["order_id"], p["unit"]) for p in mine])
        except checkout.CheckoutError:
            partial = True
    return JSONResponse({"purchases": [{**p, **details.get((p["order_id"], p["unit"]), {})} for p in mine], "partial": partial},
                        headers={"Cache-Control": "no-store"})


async def choose_login(request: Request):
    """{choose, username, password} -> {token, username, created}: the login of a new free account."""
    body = await _json_body(request)
    try:
        return await _signed_in(request, signup.choose_login, body.get("choose"), body.get("username"), body.get("password"))
    except (signup.SignupError, accounts.AccountError) as e:
        raise _signup_error(e)


_GOOGLE_COOKIE = {"key": signup.GOOGLE_COOKIE, "path": signup.GOOGLE_COOKIE_PATH, "httponly": True, "samesite": "lax",
                  "secure": web_guest.cookie_settings()["secure"]}


async def google_signin_start(request: Request):
    """Off to Google's sign-in page, with a short-lived cookie that ties the answer to this browser."""
    try:
        key, url = await asyncio.to_thread(signup.google_start, _client_ip(request))
    except signup.SignupError as e:
        return RedirectResponse("/webapp/?login=1&google_error=" + e.code, status_code=302)
    response = RedirectResponse(url, status_code=302)
    response.set_cookie(value=key, max_age=signup.GOOGLE_SECONDS, **_GOOGLE_COOKIE)
    return response


async def google_signin_callback(request: Request):
    """Back from Google. The app then asks for the session itself (google_signin_finish): no token in any address."""
    try:
        if request.query_params.get("error"):
            raise signup.SignupError("The Google sign-in was cancelled.", "cancelled")
        await asyncio.to_thread(signup.google_callback, request.cookies.get(signup.GOOGLE_COOKIE),
                                request.query_params.get("state"), request.query_params.get("code"))
    except signup.SignupError as e:
        return RedirectResponse("/webapp/?login=1&google_error=" + e.code, status_code=302)
    return RedirectResponse("/webapp/?google=1", status_code=302)


async def google_signin_finish(request: Request):
    _can_choose(await _json_body(request))
    try:
        response = await _signed_in(request, signup.sign_in, signup.google_finish(request.cookies.get(signup.GOOGLE_COOKIE)), "google")
    except (signup.SignupError, accounts.AccountError) as e:
        raise _signup_error(e)
    response.delete_cookie(**_GOOGLE_COOKIE)
    return response


async def web_guest_endpoint(request: Request):
    """
    The website's "Continue as guest" (web_guest.py): a signed cookie with an anonymous guest id, guest limits only.
    A still-valid guest cookie is kept (no new id). New ids are capped per client address and day.
    """
    if _bearer_token(request) or request.headers.get("x-telegram-init-data"):
        raise ApiError(status_code=400, detail="You're already signed in.")
    if request.headers.get(web_guest.HEADER) != "1":
        # Only the app itself (a custom header: another site's page can't send it without a CORS preflight this
        # server never grants), so a cross-site form can't use up a visitor's network's guest starts.
        raise ApiError(status_code=400, detail="Open the app to continue as a guest.")
    gid = web_guest.read_cookie(request.cookies.get(web_guest.COOKIE_NAME, ""))
    if gid is None:
        try:
            gid = await asyncio.to_thread(web_guest.new_guest, _client_ip(request))
        except web_guest.TooManyGuests as e:
            raise ApiError(status_code=429, detail=str(e), limit="guest_sessions")
    response = JSONResponse({"guest": True})
    response.set_cookie(value=web_guest.make_cookie(gid), max_age=web_guest.COOKIE_MAX_AGE, **web_guest.cookie_settings())
    return response


async def plans_endpoint(request: Request):
    """GET /api/plans: the plans with prices and where to buy them, for the plans sheet before anyone is signed in
    (public: the same as the shop shows)."""
    return JSONResponse({"plans": subscriptions.tier_catalog(), "credit_packs": CREDIT_PACKS,
                         "sales_bot": {"username": SALES_BOT_USERNAME, "name": SALES_BOT_NAME},
                         "shop_url": panel_link.shop_url()})


def _checkout_user(request: Request) -> dict:
    """Who is buying: {id, account, tg_id}. account: the username logged in to on the page (Authorization), else the one
    the Telegram person inside the bot is logged in to, else None. An ended sign-in or a guest is simply a visitor (id
    None); a suspended user stays refused."""
    tg_id = None
    if request.headers.get("x-telegram-init-data"):
        try:
            tg_id = int(validate_init_data(request.headers["x-telegram-init-data"])["id"])
        except AuthError:
            pass
        if tg_id and subscriptions.is_blocked(tg_id) and not subscriptions.is_admin(tg_id):
            raise ApiError(status_code=403, detail="Your access to this bot has been suspended.")
    uid = None
    if _bearer_token(request):
        try:
            user = require_user(request)
            uid, tg_id = user["id"], tg_id or user.get("tg_id")
        except ApiError as e:
            if e.status_code == 403:
                raise
    if uid is None and tg_id:
        uid = accounts.data_uid(tg_id)
        if uid != tg_id and subscriptions.is_blocked(uid) and not subscriptions.is_admin(uid):
            raise ApiError(status_code=403, detail="Your access to this bot has been suspended.")
    return {"id": uid, "account": accounts.username_for(uid) if uid else None, "tg_id": tg_id}


async def checkout_options(request: Request):
    """GET /api/checkout/options: plans, prices and payment methods as the shop has them now, and the buyer's own account."""
    user = await asyncio.to_thread(_checkout_user, request)
    try:
        data = dict(await checkout.options())
    except checkout.CheckoutError as e:
        raise ApiError(status_code=e.status, detail=e.message)

    def mine():
        import funnel
        if user["id"]:
            funnel.record(user["id"], "plans")
        name = user["account"]
        a = accounts.account(name) if name else None
        # only an account a plan can be bought for (a full or free one with an end date: accounts.shop_renew)
        if not a or a.get("disabled") or (a.get("access") or "full") not in ("full", "free") or a.get("expires_at") is None:
            return None
        return {"username": name, "email": a.get("email") or "", "plan": _plan_runs(name)}

    data["me"] = await asyncio.to_thread(mine)
    data["signed_in"] = user["account"]      # also an account without an end date: it can only buy for another one
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


def _plan_runs(name: str) -> bool:
    """Does this account have a running plan of its own (not only the free trial), so that extra credits count?"""
    name = accounts.current_name(name)
    uid = accounts.account_data_id(name)
    return bool(uid) and subscriptions._plan(uid)[1] == ("account", name)


async def _credits_need_a_plan(order: dict) -> None:
    """Extra credits only count while a plan runs: not sold to a free account or one whose plan ended."""
    try:
        items = (await checkout.options()).get("items") or []
    except checkout.CheckoutError as e:
        raise ApiError(status_code=e.status, detail=e.message)
    if not any(i.get("id") == order.get("item") and i.get("kind") == "credits" for i in items):
        return
    name = str(order["account"]["username"] or "").strip().lower()
    if accounts.account(name) and not await asyncio.to_thread(_plan_runs, name):
        raise ApiError(status_code=400, detail="Extra credits need a running plan on that account. Choose a plan first.")


async def checkout_action(request: Request):
    """POST /api/checkout/<order|status|method|receipt|details|cancel>: passed on to the shop (checkout.py)."""
    name = request.path_params["name"]
    if name not in checkout.ACTIONS:
        raise ApiError(status_code=404, detail="Not found.")
    ip = _client_ip(request)
    if not checkout.allowed(name, ip):
        raise ApiError(status_code=429, detail=checkout.TOO_MANY)
    body, tg_id = None, None
    if name == "order":      # only for someone logged in, for an account that exists (owner, 23 Dec 2026)
        user = await asyncio.to_thread(_checkout_user, request)
        if not user["account"]:
            raise ApiError(status_code=401, detail="Log in or create an account first, then place your order.")
        body, tg_id = await _json_body(request), user["tg_id"]
        given = body.get("account") if isinstance(body.get("account"), dict) else {}
        if given.get("account_type") != "renew":
            raise ApiError(status_code=400, detail="This page is out of date. Please reload it.")
        body["account"] = {"account_type": "renew", "username": given.get("username")}
        await _credits_need_a_plan(body)
    try:
        if name == "receipt":     # up to 29 MB: its place is taken before the body is read
            with checkout.receipt_slot(ip):
                try:
                    body = await asyncio.wait_for(_json_body(request), checkout.RECEIPT_READ_SECONDS)
                except asyncio.TimeoutError:
                    raise ApiError(status_code=408, detail="The upload took too long. Please try again.")
                data = await checkout.act(name, body, ip)
        else:
            data = await checkout.act(name, body if body is not None else await _json_body(request), ip, tg_id)
        return JSONResponse(data, headers={"Cache-Control": "no-store"})
    except checkout.CheckoutError as e:
        raise ApiError(status_code=e.status, detail=e.message)


async def web_logout_endpoint(request: Request):
    accounts.web_logout(_bearer_token(request))
    response = JSONResponse({"ok": True})
    response.delete_cookie(**web_guest.cookie_settings())
    return response


async def login_endpoint(request: Request):
    user = require_user(request)
    if user.get("guest"):
        raise ApiError(status_code=400, detail="Log in with your username and password on the login screen.")
    if user.get("web"):
        raise ApiError(status_code=400, detail="You're already logged in.")
    body = await _json_body(request)
    try:
        name = await asyncio.to_thread(accounts.login, user["tg_id"], body.get("username"), body.get("password"))
    except accounts.AccountError as e:
        raise ApiError(status_code=400, detail=str(e))
    asyncio.create_task(_offer_earlier_data(user["tg_id"], name))
    acct = accounts.linked_account(user["tg_id"])
    if acct and (acct.get("access") or "full") == "full" and (not acct.get("expires_at") or acct["expires_at"] > time.time()):
        import promos   # 🎁 a paid account in use: the funnel's "bought", and a running trial ends
        try:
            await asyncio.to_thread(promos.bought, user["tg_id"])
        except Exception:
            logger.exception("promo: after a login")   # never fails the login
    return JSONResponse({"username": name})


async def _offer_earlier_data(telegram_id: int, username: str) -> None:
    """
    Books and notes this Telegram account kept under its own id before it
    logged in: the person is asked in the chat whether to bring them into
    the account (shared with everyone who uses it) or keep them apart.
    """
    import data_migration
    from keyboards import data_offer_kb
    found = await asyncio.to_thread(data_migration.offer_for, telegram_id, username)
    if not found:
        return
    what = []
    if found["books"]:
        what.append(f"{found['books']} book(s)")
    if found["files"]:
        what.append("notes, flashcards, patients or history")
    try:
        await tg_bot.send_message(
            telegram_id,
            f"You're logged in to {username}. This Telegram account still has its own "
            f"{' and '.join(what)} from before.\n\nBring them into {username}? Everyone who "
            f"uses {username} (here and on medicaltoolkit.app) will see them. If you keep them "
            f"apart, you'll see them again whenever you're logged out.",
            reply_markup=data_offer_kb(username),
        )
    except Exception:
        logger.warning("Couldn't ask %s about earlier data for %s", telegram_id, username)


async def logout_endpoint(request: Request):
    user = require_user(request)
    if user.get("web"):
        # On the website, logging out ends this device's session; it doesn't
        # unlink the account from its Telegram account. A guest's cookie goes too.
        accounts.web_logout(_bearer_token(request))
        response = JSONResponse({"ok": True})
        response.delete_cookie(**web_guest.cookie_settings())
        return response
    accounts.logout(user["tg_id"])
    return JSONResponse({"ok": True})


def _account_call(fn, *args):
    try:
        return fn(*args)
    except accounts.AccountError as e:
        raise ApiError(status_code=400, detail=str(e))


async def admin_accounts_list(request: Request):
    _require_admin(request)

    def build():
        costs = cost_ledger.costs_by_user()
        costs_30 = cost_ledger.costs_by_user(30)
        out = accounts.list_accounts()
        for a in out:
            a["cost_usd"] = round(sum(costs.get(u, 0.0) for u in a["user_ids"]), 4)
            a["cost_30d_usd"] = round(sum(costs_30.get(u, 0.0) for u in a["user_ids"]), 4)
            try:
                a["credits"] = subscriptions.account_credit_status(a["username"])
            except Exception:
                logger.exception("Credit status failed for %s", a["username"])
                a["credits"] = None
        return out

    tiers = [{"tier": t, "label": TIERS[t]["label"]} for t in TIER_ORDER]
    try:
        plan_costs = await asyncio.to_thread(subscriptions.plan_cost_report, 30)
    except Exception:
        logger.exception("Plan cost report failed")
        plan_costs = None
    return JSONResponse({"accounts": await asyncio.to_thread(build), "now": time.time(), "tiers": tiers,
                         "plan_costs": plan_costs})


async def admin_account_create(request: Request):
    _require_admin(request)
    body = await _json_body(request)
    extra = body.get("extra_credits") or 0
    if type(extra) is not int or not (0 <= extra <= 100000):
        raise ApiError(status_code=400, detail="Extra credits must be a whole number.")
    name, password = await asyncio.to_thread(
        _account_call, accounts.create_account, body.get("username"), (body.get("password") or None),
        _text(body, "note", 200), body.get("email"), body.get("days"), body.get("tier"),
    )
    if extra:
        # A credit pack sold together with the plan.
        def add():
            subscriptions.add_extra_credits(extra, username=name)
            accounts.log_event(name, {"kind": "credits", "detail": f"+{extra} extra credits"})
        await asyncio.to_thread(add)
    return JSONResponse({"username": name, "password": password, "extra_credits": extra})


async def admin_account_tier(request: Request):
    """Move an account to another plan (basic, pro, max)."""
    _require_admin(request)
    body = await _json_body(request)
    tier = await asyncio.to_thread(_account_call, accounts.set_tier, request.path_params["username"], body.get("tier"))
    return JSONResponse({"tier": tier})


async def admin_account_credits(request: Request):
    """Add extra credits (a pack sold in the sales bot) to an account; a negative number takes them back."""
    _require_admin(request)
    body = await _json_body(request)
    try:
        credits = float(body.get("credits"))
    except (TypeError, ValueError):
        raise ApiError(status_code=400, detail="Enter a number of credits.")
    if not credits or abs(credits) > 100000:
        raise ApiError(status_code=400, detail="Enter a number of credits.")
    name = request.path_params["username"]

    def run():
        try:
            subscriptions.add_extra_credits(credits, username=name)
        except ValueError as e:
            raise ApiError(status_code=400, detail=str(e))
        accounts.log_event(accounts.clean_username(name), {"kind": "credits", "detail": f"{credits:+g} extra credits"})
        return subscriptions.account_credit_status(name)

    return JSONResponse({"credits": await asyncio.to_thread(run)})


def _require_shop(request: Request) -> None:
    """A call from the sales bot (@MedicAccounts_bot): it carries the shared key SHOP_API_KEY in X-Shop-Key. Without
    that variable set these endpoints are off (404)."""
    import hmac

    key = os.environ.get("SHOP_API_KEY", "").strip()
    if not key:
        raise ApiError(status_code=404, detail="Not found.")
    if not hmac.compare_digest(request.headers.get("X-Shop-Key", "").encode(), key.encode()):
        raise ApiError(status_code=403, detail="Wrong key.")


def _shop_tier(body: dict) -> str:
    tier = body.get("tier")
    if tier not in TIERS:
        raise ApiError(status_code=400, detail="Choose a plan: basic, pro or max.")
    return tier


async def shop_account_create(request: Request):
    """The sales bot registers a new account a customer paid for: {username, password, email, tier, days, note}.
    The same order (note) sent again answers 200 again (accounts.shop_create)."""
    _require_shop(request)
    body = await _json_body(request)
    if not body.get("password"):
        raise ApiError(status_code=400, detail="A password is needed.")
    tier = _shop_tier(body)
    result = await asyncio.to_thread(
        _account_call, accounts.shop_create, body.get("username"), str(body.get("password")), body.get("email"),
        tier, body.get("days"), _text(body, "note", 200),
    )
    await asyncio.to_thread(_shop_bought, body, body.get("email"))
    await _tell_buyer(body, f"✅ Your plan is ready. Open the app, tap Log in and use the username "
                            f"{accounts.clean_username(body.get('username'))} with the password you chose.")
    return JSONResponse(result)


async def _tell_buyer(body: dict, text: str) -> None:
    """A plan bought in the checkout inside this bot (the shop sends tell_buyer): this bot tells the buyer it's ready."""
    try:
        if body.get("tell_buyer") is True and body.get("buyer_id"):
            asyncio.create_task(_send_texts(int(body["buyer_id"]), [text]))
    except (TypeError, ValueError):
        pass


def _login_hint(body: dict, name: str) -> str:
    """For a buyer whose Telegram isn't logged in to the account they bought for."""
    try:
        here = accounts.username_for(int(body["buyer_id"])) == name
    except (KeyError, TypeError, ValueError):
        here = False
    return "" if here else f" To use it here: open the app, tap Log in and use the username {name} and its password."


def _shop_bought(body: dict, email=None) -> None:
    """🎁 After a plan was applied: the buyer's Telegram id (buyer_id, when the shop sends it) reached "bought" and their
    trial ends; an iMD bonus waiting for this email goes on the new account. Never fails the purchase."""
    import promos
    try:
        if body.get("buyer_id") not in (None, ""):
            promos.bought(int(body["buyer_id"]))
        if email:
            promos.apply_pending_email(email)
    except Exception:
        logger.exception("promo: after a shop purchase")


async def shop_account_check(request: Request):
    """Before payment: {username, email?, tier?, days?} → is the username valid, does it exist, may this plan be
    bought for it (renew_problem), is the email free."""
    _require_shop(request)
    body = await _json_body(request)
    try:
        name = accounts.clean_username(body.get("username"))
    except accounts.AccountError as e:
        return JSONResponse({"valid": False, "exists": False, "detail": str(e)})
    a = accounts.account(name)
    renewable = bool(a) and (a.get("access") or "full") in ("full", "free") and not a.get("disabled") and a.get("expires_at") is not None
    out = {"valid": True, "exists": bool(a), "renewable": renewable, "username": name, "tier": accounts.clean_tier(a.get("tier")) if a else None,
           "expires_at": a.get("expires_at") if a else None}
    if body.get("tier"):
        try:
            out["renew_problem"] = accounts.shop_renew_problem(a, str(body.get("tier")), body.get("days"))
        except accounts.AccountError as e:
            out["renew_problem"] = str(e)
    if body.get("email"):
        try:
            email = accounts.clean_email(body.get("email"))
            out["email_taken"] = accounts.email_held(email)
        except accounts.AccountError as e:
            out["email_problem"] = str(e)
    return JSONResponse(out)


async def shop_account_renew(request: Request):
    """The sales bot: a plan bought for an existing account: {username, tier, days, note}. See accounts.shop_renew."""
    _require_shop(request)
    body = await _json_body(request)
    tier = _shop_tier(body)
    result = await asyncio.to_thread(_account_call, accounts.shop_renew, body.get("username"), tier,
                                     body.get("days"), _text(body, "note", 200))
    await asyncio.to_thread(_shop_bought, body)
    name = accounts.current_name(accounts.clean_username(body.get("username")))
    await _tell_buyer(body, f"✅ Your plan is active on the account {name}." + _login_hint(body, name))
    return JSONResponse({"username": accounts.clean_username(body.get("username")), **result})


async def shop_account_credits(request: Request):
    """The sales bot: a credit pack bought for an existing account: {username, credits, note}. Applied once per
    order: the order is claimed first (accounts.shop_credits_claim), so two requests at once can't both add."""
    _require_shop(request)
    body = await _json_body(request)
    try:
        credits = float(body.get("credits"))
    except (TypeError, ValueError):
        raise ApiError(status_code=400, detail="Enter a number of credits.")
    if not 0 < credits <= 100000:
        raise ApiError(status_code=400, detail="Enter a number of credits.")
    note = _text(body, "note", 200)

    def run():
        name = accounts.current_name(accounts.clean_username(body.get("username")))
        if not accounts.shop_credits_claim(name, note):
            return name, False
        added = False
        try:
            subscriptions.add_extra_credits(credits, username=name, order=note)
            added = True
        except ValueError as e:
            raise accounts.AccountError(str(e))
        finally:
            accounts.shop_credits_done(name, note, added)
        accounts.log_event(name, {"kind": "credits", "detail": f"+{credits:g} extra credits (sales bot: {note})"})
        return name, True

    name, changed = await asyncio.to_thread(_account_call, run)
    status = await asyncio.to_thread(subscriptions.account_credit_status, name)
    if changed:
        await _tell_buyer(body, f"✅ {credits:g} extra credits were added to the account {name}." + _login_hint(body, name))
    return JSONResponse({"username": name, "changed": changed, "extra": (status or {}).get("extra")})


async def shop_imd_gift(request: Request):
    """🎁 The sales bot delivered a unit with the bonus: {key, telegram_id | email, days?, password?} -> 15 days of Basic
    (a website customer with no account gets one, with this password: promos.grant_imd_gift)
    (promos.grant_imd_gift; the same key again changes nothing). {status: applied/pending/skipped, detail}."""
    _require_shop(request)
    body = await _json_body(request)
    import promos
    try:
        days = int(body.get("days") or IMD_GIFT_DAYS)
    except (TypeError, ValueError):
        raise ApiError(status_code=400, detail="Odd days.")
    if not 1 <= days <= IMD_GIFT_DAYS:   # never more than the bonus's 15 days of Basic
        raise ApiError(status_code=400, detail="Odd days.")
    try:
        password = str(body.get("password") or "")[:128]
        if password and len(password) < 8:
            raise ValueError("Odd password.")
        result = await asyncio.to_thread(promos.grant_imd_gift, _text(body, "key", 120), body.get("telegram_id"),
                                         body.get("email"), days, password or None)
    except ValueError as e:
        raise ApiError(status_code=400, detail=str(e))
    return JSONResponse(result)


async def admin_account_access(request: Request):
    """Extend, reset or remove the end date of an account's access."""
    _require_admin(request)
    body = await _json_body(request)
    mode = body.get("mode") if body.get("mode") in ("extend", "set", "unlimited") else "extend"
    result = await asyncio.to_thread(_account_call, accounts.set_access, request.path_params["username"], body.get("days"), mode)
    return JSONResponse(result)


async def admin_account_email(request: Request):
    _require_admin(request)
    body = await _json_body(request)
    await asyncio.to_thread(_account_call, accounts.set_email, request.path_params["username"], body.get("email"))
    return JSONResponse({"ok": True})


async def admin_account_password(request: Request):
    _require_admin(request)
    body = await _json_body(request)
    password = await asyncio.to_thread(_account_call, accounts.reset_password, request.path_params["username"], body.get("password") or None)
    return JSONResponse({"password": password})


async def admin_account_unlink(request: Request):
    _require_admin(request)
    _account_call(accounts.unlink, request.path_params["username"])
    return JSONResponse({"ok": True})


async def admin_account_disable(request: Request):
    _require_admin(request)
    body = await _json_body(request)
    _account_call(accounts.set_disabled, request.path_params["username"], bool(body.get("disabled")))
    return JSONResponse({"ok": True})


async def admin_account_delete(request: Request):
    _require_admin(request)
    _account_call(accounts.delete_account, request.path_params["username"])
    return JSONResponse({"ok": True})


def panel_admin(fn):
    """An account action called by the owner's admin panel (its 🩺 Toolkit tab) with the panel's key instead of an admin's
    sign-in: the same function as in the app's Users screen. Never cached; the key is checked before anything is read."""
    async def run(request: Request):
        refused = panel_link.refuse_caller(request)
        if refused is not None:
            return refused
        request.state.panel_admin = True
        response = await fn(request)
        response.headers["Cache-Control"] = "no-store"
        return response
    return run


async def panel_accounts_list(request: Request):
    """The app's Users list, with the plans and credit packs the panel's "create an account" form offers."""
    data = json.loads((await admin_accounts_list(request)).body)
    for a in data["accounts"]:
        a.pop("user_ids", None)
    data["plans"] = [{"tier": p["tier"], "label": p["label"], "monthly_credits": p.get("monthly_credits"),
                      "prices_usd": p.get("prices_usd") or {}} for p in subscriptions.tier_catalog()]
    data["credit_packs"] = CREDIT_PACKS
    return JSONResponse(data)


async def panel_account_view(request: Request):
    name = request.path_params["username"]
    if await asyncio.to_thread(accounts.account, name) is None:
        raise ApiError(status_code=404, detail="That account no longer exists.")
    return await admin_account_log(request)


async def admin_account_log(request: Request):
    _require_admin(request)
    name = request.path_params["username"]

    def build():
        data = _account_call(accounts.read_log, name)
        data["account"] = accounts.account(name)
        ids = accounts.account_user_ids(name)
        data["costs"] = cost_ledger.user_costs(ids)
        if data["account"] is not None:
            tier = accounts.clean_tier(data["account"].get("tier"))
            data["account"]["tier"] = tier
            data["account"]["devices"] = accounts.device_limit(name)
            data["credits"] = subscriptions.account_credit_status(name)
        return data

    return JSONResponse(await asyncio.to_thread(build))




_SITE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "site")
_SITE_ORIGIN = "https://medicaltoolkit.app"


async def _landing(request):
    """medicaltoolkit.app/: the landing page (information only; Try the app opens /webapp/)."""
    return FileResponse(os.path.join(_SITE_DIR, "index.html"), media_type="text/html",
                        headers={"Cache-Control": "no-cache"})


def _legal_page(name):
    """/privacy and /terms (owner, 21 Dec 2026)."""
    async def page(request):
        return FileResponse(os.path.join(_SITE_DIR, name), media_type="text/html", headers={"Cache-Control": "no-cache"})
    return page


# Topic pages, one per search people make (owner, 21 Dec 2026); built by site/build_topics.py.
_TOPIC_SLUGS = ("drug-interaction-checker", "clinical-calculators", "renal-dose-adjustment",
                "ask-medical-textbooks-ai", "medical-flashcards-anki", "medical-case-practice")
# One page per popular calculator (build_topics.CALC_PAGES), in site/topics/ too
_CALC_SLUGS = ("curb-65-calculator", "cha2ds2-vasc-calculator", "has-bled-calculator", "heart-score-calculator",
               "wells-score-pe-calculator", "wells-score-dvt-calculator", "glasgow-coma-scale-calculator",
               "alvarado-score-calculator", "child-pugh-score-calculator", "centor-score-calculator", "phq-9-calculator",
               "gad-7-calculator")
_TOPIC_SLUGS += _CALC_SLUGS
# The home page's tabs, each its own page (owner, 21 Dec 2026: keep the home page short), in site/pages/.
_TAB_SLUGS = ("how-it-works", "how-to-download", "plans", "guides", "faq")
# "How it works": one page per category (owner, 28 Dec 2026), in site/how/; built by build_howto.py
_HOW_SLUGS = tuple("how-it-works/" + n for n in (
    "getting-started", "add-your-book", "pdf-reader", "highlights-notes", "ask-your-books", "summaries", "quizzes", "flashcards",
    "patient-case-practice", "drug-interactions", "drug-lookup", "patient-drug-lists", "calculators"))
_SITE_PAGES = ("/", "/privacy", "/terms", "/checkout") + tuple("/" + s for s in _TOPIC_SLUGS + _TAB_SLUGS + _HOW_SLUGS)


async def _robots(request):
    topics = "".join(f"Allow: /{s}\n" for s in _TAB_SLUGS + _HOW_SLUGS + _TOPIC_SLUGS)
    return Response(f"User-agent: *\nAllow: /$\nAllow: /privacy\nAllow: /terms\n{topics}Allow: /site/\nDisallow: /api/\nDisallow: /webapp/\n\n"
                    f"Sitemap: {_SITE_ORIGIN}/sitemap.xml\n", media_type="text/plain")


async def _sitemap(request):
    return Response('<?xml version="1.0" encoding="UTF-8"?>\n'
                    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                    f'<url><loc>{_SITE_ORIGIN}/</loc><changefreq>weekly</changefreq><priority>1.0</priority></url>'
                    + "".join(f'<url><loc>{_SITE_ORIGIN}/{s}</loc><changefreq>monthly</changefreq><priority>0.8</priority></url>'
                              for s in _TAB_SLUGS + _HOW_SLUGS + _TOPIC_SLUGS) +
                    f'<url><loc>{_SITE_ORIGIN}/privacy</loc><changefreq>yearly</changefreq><priority>0.3</priority></url>'
                    f'<url><loc>{_SITE_ORIGIN}/terms</loc><changefreq>yearly</changefreq><priority>0.3</priority></url>'
                    '</urlset>\n', media_type="application/xml")

routes = [
    Route("/api/books", list_books, methods=["GET"]),
    Route("/api/today", today, methods=["GET"]),
    Route("/api/version", app_version, methods=["GET"]),
    Route("/api/uploads", upload_start, methods=["POST"]),
    Route("/api/uploads/{upload_id}/chunk", upload_chunk, methods=["PUT"]),
    Route("/api/uploads/{upload_id}/finish", upload_finish, methods=["POST"]),
    Route("/api/uploads/{upload_id}/complete", upload_complete_direct, methods=["POST"]),
    Route("/api/uploads/{upload_id}", upload_cancel, methods=["DELETE"]),
    Route("/api/books/{book_id}", get_book, methods=["GET"]),
    Route("/api/books/{book_id}", delete_book, methods=["DELETE"]),
    Route("/api/books/{book_id}/rename", rename_book, methods=["POST"]),
    Route("/api/books/{book_id}/cover", set_cover_color, methods=["POST"]),
    Route("/api/books/{book_id}/bookmark", set_bookmark, methods=["POST"]),
    Route("/api/books/{book_id}/file", get_book_file, methods=["GET"]),
    Route("/api/books/{book_id}/jobs/{job_type}", get_job_status, methods=["GET"]),
    Route("/api/books/{book_id}/jobs/{job_type}/cancel", cancel_job, methods=["POST"]),
    Route("/api/jobs", list_user_jobs, methods=["GET"]),
    Route("/api/books/{book_id}/chapters", divide_into_chapters, methods=["POST"]),
    Route("/api/books/{book_id}/chapters/send", _full_only(send_chapter_files, "Sending chapter files"), methods=["POST"]),
    Route("/api/books/{book_id}/summarize", summarize, methods=["POST"]),
    Route("/api/books/{book_id}/summarize/export", _export(export_summary_pdf), methods=["POST"]),
    Route("/api/books/{book_id}/index", index_book, methods=["POST"]),
    Route("/api/books/{book_id}/ask", ask_book, methods=["POST"]),
    Route("/api/books/{book_id}/ask/export", _export(export_answer_pdf), methods=["POST"]),
    Route("/api/books/{book_id}/qa/sessions", list_qa_sessions_endpoint, methods=["GET"]),
    Route("/api/books/{book_id}/qa/sessions/{session_id}", get_qa_session_endpoint, methods=["GET"]),
    Route("/api/books/{book_id}/case", create_case, methods=["POST"]),
    Route("/api/books/{book_id}/cases", list_cases, methods=["GET"]),
    Route("/api/cases/{case_id}", get_case, methods=["GET"]),
    Route("/api/cases/{case_id}", delete_case, methods=["DELETE"]),
    Route("/api/cases/{case_id}/message", case_message, methods=["POST"]),
    Route("/api/cases/{case_id}/hear", case_hear, methods=["POST"]),
    Route("/api/cases/{case_id}/say/{index:int}", case_say, methods=["GET"]),
    Route("/api/cases/{case_id}/finish", case_finish, methods=["POST"]),
    Route("/api/cases/{case_id}/export", _export(case_export), methods=["POST"]),
    Route("/api/calculators", calc_catalog, methods=["GET"]),
    Route("/api/calculators/{calc_id}", calc_compute, methods=["POST"]),
    Route("/api/books/{book_id}/quiz", create_quiz, methods=["POST"]),
    Route("/api/books/{book_id}/quiz/attempts", save_quiz_attempt_endpoint, methods=["POST"]),
    Route("/api/books/{book_id}/quiz/attempts", list_quiz_attempts_endpoint, methods=["GET"]),
    Route("/api/books/{book_id}/quiz/attempts/{attempt_id}", get_quiz_attempt_endpoint, methods=["GET"]),
    Route("/api/books/{book_id}/quiz/attempts/{attempt_id}/export", _export(export_quiz_attempt_pdf), methods=["POST"]),
    Route("/api/books/{book_id}/flashcards/export-pdf", _export(export_flashcards_pdf), methods=["POST"]),
    Route("/api/books/{book_id}/flashcards", list_flashcards_endpoint, methods=["GET"]),
    Route("/api/books/{book_id}/flashcards", delete_flashcards_endpoint, methods=["DELETE"]),
    Route("/api/books/{book_id}/flashcards/generate", generate_flashcards_endpoint, methods=["POST"]),
    Route("/api/books/{book_id}/flashcards/review", review_flashcard_endpoint, methods=["POST"]),
    Route("/api/books/{book_id}/flashcards/export", _export(export_flashcards_endpoint), methods=["POST"]),
    Route("/api/books/{book_id}/notes", list_notes_endpoint, methods=["GET"]),
    Route("/api/books/{book_id}/notes", add_note_endpoint, methods=["POST"]),
    Route("/api/books/{book_id}/notes/{note_id}", delete_note_endpoint, methods=["DELETE"]),
    Route("/api/books/{book_id}/highlights", list_highlights_endpoint, methods=["GET"]),
    Route("/api/books/{book_id}/highlights", add_highlight_endpoint, methods=["POST"]),
    Route("/api/books/{book_id}/highlights/export", _export(export_highlights_pdf), methods=["POST"]),
    Route("/api/books/{book_id}/highlights/{hl_id}", update_highlight_endpoint, methods=["PATCH"]),
    Route("/api/books/{book_id}/highlights/{hl_id}", delete_highlight_endpoint, methods=["DELETE"]),
    Route("/api/books/{book_id}/search", search_book_endpoint, methods=["GET"]),
    Route("/api/books/{book_id}/explain", explain_selection_endpoint, methods=["POST"]),
    Route("/api/books/{book_id}/flashcards/from-selection", flashcards_from_selection_endpoint, methods=["POST"]),
    Route("/api/request-book", request_book_endpoint, methods=["POST"]),
    Route("/api/drugs/search", drug_search, methods=["GET"]),
    Route("/api/drugs/resolve", drug_resolve, methods=["POST"]),
    Route("/api/patients", patients_list, methods=["GET"]),
    Route("/api/patients", patient_create, methods=["POST"]),
    Route("/api/patients/{patient_id}", patient_check, methods=["GET", "PUT"]),
    Route("/api/patients/{patient_id}", patient_delete, methods=["DELETE"]),
    Route("/api/patients/{patient_id}/review", patient_review, methods=["POST"]),
    Route("/api/patients/{patient_id}/dismiss", patient_dismiss, methods=["POST"]),
    Route("/api/patients/{patient_id}/export", _export(patient_export), methods=["POST"]),
    Route("/api/drugs/interactions", drug_interactions, methods=["POST"]),
    Route("/api/drugs/ask", drug_ask, methods=["POST"]),
    Route("/api/drugs/websites", drug_websites, methods=["GET"]),
    Route("/api/me", me_endpoint, methods=["GET"]),
    Route("/api/visit", visit_endpoint, methods=["POST"]),   # 📊 visits for the owner's admin panel (visits.py)
    Route("/api/shared/books/{book_id}/library", shared_book_library_toggle, methods=["POST"]),
    Route("/api/account/login", login_endpoint, methods=["POST"]),
    Route("/api/web/login", web_login_endpoint, methods=["POST"]),
    Route("/api/web/guest", web_guest_endpoint, methods=["POST"]),
    Route("/api/web/signin", signin_options, methods=["GET"]),
    Route("/api/web/signup", password_signup, methods=["POST"]),
    Route("/api/web/email/start", email_signin_start, methods=["POST"]),
    Route("/api/web/email/finish", email_signin_finish, methods=["POST"]),
    Route("/api/web/choose", choose_login, methods=["POST"]),
    Route("/api/web/forgot", password_forgot, methods=["POST"]),
    Route("/api/account/change", account_change, methods=["POST"]),
    Route("/api/account/purchases", account_purchases, methods=["GET"]),
    Route("/api/web/google/start", google_signin_start, methods=["GET"]),
    Route("/api/web/google/callback", google_signin_callback, methods=["GET"]),
    Route("/api/web/google/finish", google_signin_finish, methods=["POST"]),
    Route("/api/plans", plans_endpoint, methods=["GET"]),
    Route("/api/me/specialty", set_my_specialty, methods=["POST"]),
    Route("/api/me/language", set_my_language, methods=["POST"]),
    Route("/api/admin/accounts/find-password", admin_accounts_find_password, methods=["POST"]),
    Route("/api/web/logout", web_logout_endpoint, methods=["POST"]),
    Route("/api/account/logout", logout_endpoint, methods=["POST"]),
    Route("/api/admin/accounts", admin_accounts_list, methods=["GET"]),
    Route("/api/admin/accounts", admin_account_create, methods=["POST"]),
    Route("/api/shop/account", shop_account_create, methods=["POST"]),
    Route("/api/shop/account/check", shop_account_check, methods=["POST"]),
    Route("/api/shop/account/renew", shop_account_renew, methods=["POST"]),
    Route("/api/shop/account/credits", shop_account_credits, methods=["POST"]),
    Route("/api/shop/imd_gift", shop_imd_gift, methods=["POST"]),
    Route("/api/panel/stats", panel_link.http_panel_stats, methods=["GET"]),   # 🔐 the owner's admin panel (read-only)
    Route("/api/panel/accounts", panel_admin(panel_accounts_list), methods=["GET"]),
    Route("/api/panel/accounts", panel_admin(admin_account_create), methods=["POST"]),
    Route("/api/panel/accounts/{username}", panel_admin(panel_account_view), methods=["GET"]),
    *[Route("/api/panel/accounts/{username}/" + action, panel_admin(fn), methods=["POST"]) for action, fn in (
        ("access", admin_account_access), ("tier", admin_account_tier), ("credits", admin_account_credits),
        ("email", admin_account_email), ("password", admin_account_password), ("unlink", admin_account_unlink),
        ("disable", admin_account_disable), ("delete", admin_account_delete))],
    Route("/api/admin/accounts/{username}/password", admin_account_password, methods=["POST"]),
    Route("/api/admin/accounts/{username}/unlink", admin_account_unlink, methods=["POST"]),
    Route("/api/admin/accounts/{username}/disable", admin_account_disable, methods=["POST"]),
    Route("/api/admin/accounts/{username}/log", admin_account_log, methods=["GET"]),
    Route("/api/admin/accounts/{username}/access", admin_account_access, methods=["POST"]),
    Route("/api/admin/accounts/{username}/tier", admin_account_tier, methods=["POST"]),
    Route("/api/admin/accounts/{username}/credits", admin_account_credits, methods=["POST"]),
    Route("/api/admin/accounts/{username}/email", admin_account_email, methods=["POST"]),
    Route("/api/admin/accounts/{username}", admin_account_delete, methods=["DELETE"]),
    Route("/api/ask/library", ask_library, methods=["GET"]),
    Route("/api/ask/multi", ask_multi, methods=["POST"]),
    Route("/api/ask/topics", ask_topics, methods=["GET"]),
    Route("/api/ask/topics/{topic_id}", ask_topic, methods=["GET"]),
    Route("/api/ask/topics/{topic_id}", ask_topic_delete, methods=["DELETE"]),
    Route("/api/ask/export", _export(ask_export), methods=["POST"]),
    Route("/api/admin/web/sites", web_sites, methods=["GET"]),
    Route("/api/admin/web/sites/{site_id}", web_site_update, methods=["POST"]),
    Route("/api/admin/web/sites/{site_id}", web_site_delete, methods=["DELETE"]),
    Route("/api/admin/web/sites/{site_id}/relogin", web_site_relogin, methods=["POST"]),
    Route("/api/admin/web/sites/{site_id}/test", web_site_test, methods=["POST"]),
    Route("/api/admin/web/browser/open", web_browser_open, methods=["POST"]),
    Route("/api/admin/web/browser/frame", web_browser_frame, methods=["GET"]),
    Route("/api/admin/web/browser/action", web_browser_action, methods=["POST"]),
    Route("/api/admin/web/browser/save", web_browser_save, methods=["POST"]),
    Route("/api/admin/web/browser/close", web_browser_close, methods=["POST"]),
    Route("/api/suggest-book", suggest_book, methods=["POST"]),
    Route("/api/feedback", send_feedback, methods=["POST"]),
    Route("/api/shared/specialties", shared_add_specialty, methods=["POST"]),
    Route("/api/shared/specialties/remove", shared_remove_specialty, methods=["POST"]),
    Route("/api/shared/upload", shared_upload, methods=["POST"]),
    Route("/api/shared/publish", shared_publish, methods=["POST"]),
    Route("/api/shared/books/{book_id}/index", shared_reindex, methods=["POST"]),
    Route("/api/shared/books/{book_id}", shared_delete_book, methods=["DELETE"]),
    Route("/api/shared/books/{book_id}/rename", shared_rename, methods=["POST"]),
    Route("/api/shared/books/{book_id}/volume", shared_set_volume, methods=["POST"]),
    Route("/api/uploads/appeal", upload_appeal, methods=["POST"]),
    Route("/api/bug-report", bug_report, methods=["POST"]),
    Route("/api/shared/books/{book_id}/cover", shared_book_cover, methods=["GET"]),
    Route("/api/books/{book_id}/cover", book_cover, methods=["GET"]),
    # The website's front door (owner, 21 Dec 2026): the landing page for everyone (site/); the app itself lives
    # under /webapp/, behind its Try the app button. robots.txt and sitemap.xml for search engines.
    Route("/", _landing, methods=["GET", "HEAD"]),
    Route("/privacy", _legal_page("privacy.html"), methods=["GET", "HEAD"]),
    Route("/terms", _legal_page("terms.html"), methods=["GET", "HEAD"]),
    Route("/checkout", _legal_page("checkout.html"), methods=["GET", "HEAD"]),   # buying a plan (checkout.py)
    Route("/api/checkout/options", checkout_options, methods=["GET"]),
    Route("/api/checkout/{name}", checkout_action, methods=["POST"]),
    *[Route("/" + s, _legal_page(f"topics/{s}.html"), methods=["GET", "HEAD"]) for s in _TOPIC_SLUGS],
    *[Route("/" + s, _legal_page(f"pages/{s}.html"), methods=["GET", "HEAD"]) for s in _TAB_SLUGS],
    *[Route("/" + s, _legal_page(f"how/{s.split('/')[1]}.html"), methods=["GET", "HEAD"]) for s in _HOW_SLUGS],
    # the tabs' first addresses (renamed 22 Dec 2026)
    Route("/get-the-app", lambda r: RedirectResponse("/how-to-download", status_code=301), methods=["GET", "HEAD"]),
    Route("/features", lambda r: RedirectResponse("/how-it-works", status_code=301), methods=["GET", "HEAD"]),
    Route("/questions", lambda r: RedirectResponse("/faq", status_code=301), methods=["GET", "HEAD"]),
    Route("/robots.txt", _robots, methods=["GET"]),
    Route("/sitemap.xml", _sitemap, methods=["GET"]),
    Mount("/site", app=StaticFiles(directory=_SITE_DIR), name="site"),
    Mount("/webapp", app=StaticFiles(directory=_WEBAPP_DIR, html=True), name="webapp"),
]


# Every request body is limited -- the JSON ones were read whole into
# memory with no cap (a multi-GB "note" was accepted). Uploads have their
# own per-chunk and per-file limits and are exempt.
_MAX_BODY_BYTES = 2 * 1024 * 1024
_UNLIMITED_BODY_PATHS = re.compile(r"^/api/(uploads/[^/]+/chunk|upload|shared/upload)$")
# A bug report carries up to two screenshots.
_LARGER_BODY_PATHS = {"/api/bug-report": 18 * 1024 * 1024, "/api/checkout/receipt": checkout.RECEIPT_MAX_BODY}


class _BodyTooLarge(Exception):
    pass


class AccountLogMiddleware:
    """
    Every /api request made by a logged-in account goes into that account's
    activity log: endpoint, status, time taken, and the error message of a
    failed one. A request that crashes is logged as a 500 before the error
    goes on to the server's own handling.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] != "http" or not path.startswith("/api/"):
            return await self.app(scope, receive, send)
        started = time.monotonic()
        status = {"code": 500}

        async def capture(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        crashed = None
        try:
            await self.app(scope, receive, capture)
        except Exception as e:
            crashed = e
            raise
        finally:
            state = scope.get("state") or {}
            uid = state.get("user_id")
            if uid is not None:
                try:
                    username = accounts.username_for(uid)
                    if username:
                        detail = state.get("error_detail")
                        if crashed is not None:
                            detail = f"Server error: {type(crashed).__name__}"
                        accounts.log_request(
                            username, scope.get("method", ""), path, status["code"],
                            (time.monotonic() - started) * 1000, detail if isinstance(detail, str) else None,
                        )
                except Exception:
                    logger.exception("Couldn't write the account activity log")


class BodySizeLimitMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or _UNLIMITED_BODY_PATHS.match(scope.get("path", "")):
            return await self.app(scope, receive, send)
        limit = _LARGER_BODY_PATHS.get(scope.get("path", ""), _MAX_BODY_BYTES)
        for name, value in scope.get("headers") or []:
            if name == b"content-length":
                try:
                    too_big = int(value) > limit
                except ValueError:
                    too_big = True
                if too_big:
                    return await self._reject(send)
        received = 0
        started = False

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise _BodyTooLarge()
            return message

        async def tracking_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _BodyTooLarge:
            if not started:
                await self._reject(send)

    @staticmethod
    async def _reject(send):
        body = b'{"detail":"That request is too large."}'
        await send({"type": "http.response.start", "status": 413,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


_IMMUTABLE_PREFIXES = ("/webapp/vendor/", "/webapp/fonts/", "/webapp/icons/")


class WebappGZipMiddleware:
    """
    Compress the app's own files (HTML, JS, CSS, the PDF engine) -- about a
    quarter of their size over a phone connection. Only /webapp/: the API's
    PDF range responses and uploads must go through untouched.
    """

    def __init__(self, app):
        from starlette.middleware.gzip import GZipMiddleware

        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=1024)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("path", "").startswith("/webapp/"):
            await self.gzip(scope, receive, send)
        else:
            await self.app(scope, receive, send)


class NoCacheStaticMiddleware(BaseHTTPMiddleware):
    """
    Forces every /webapp/* response (index.html, style.css, app.js) to be
    treated as always-stale by any standards-compliant HTTP cache.

    Added after a real deploy where a CSS/JS change (a new shelf
    background, a new button) was pushed to Railway and confirmed correct
    on disk, but Telegram's in-app WebView kept showing the OLD version
    even after the user closed and reopened the Book Shelf mini app --
    Starlette's default StaticFiles only sets ETag/Last-Modified, which
    relies on the client bothering to revalidate rather than serving
    straight from its cache, and Telegram's WebView (and some mobile
    browsers generally) has been reported to skip that and just reuse
    whatever it cached from the URL before. This can't force Telegram's
    own internal caching to behave, but it removes every OTHER layer
    (a browser disk cache, an intermediary proxy/CDN) as a possible cause,
    and is the standard fix for "I redeployed but nothing changed" issues
    with Telegram Mini Apps. See webapp/index.html's `?v=` query strings
    on style.css/app.js for the other half of this fix -- a version bump
    there changes the URL itself, which busts a cache no header can.
    """
    async def dispatch(self, request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        path = request.url.path
        if path.startswith("/api/") and "cache-control" not in response.headers:
            # Patients, cases and logs must never be kept by a browser or proxy.
            response.headers["Cache-Control"] = "no-store"
        if path.startswith(_IMMUTABLE_PREFIXES):
            # The PDF engine (1.4 MB), fonts and icons never change under the
            # same name, so the phone keeps them: with no-store they were
            # downloaded again on every visit, and the PDF engine again for
            # every book opened. A new version must get a new file name.
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            response.headers["Content-Security-Policy"] = _WEBAPP_CSP
        elif path in _SITE_PAGES or path.startswith("/site/"):
            # the landing page: its own scripts only, the same CSP as the app; pictures and styles cached a day
            if path.startswith("/site/"):
                response.headers["Cache-Control"] = "public, max-age=86400"
            response.headers["Content-Security-Policy"] = _WEBAPP_CSP
        elif path.startswith("/webapp/") or path == "/webapp":
            response.headers["Cache-Control"] = "no-store, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            # Scripts only from this server and Telegram's SDK, and no eval:
            # an injected attribute or a hostile PDF font can't run code, and
            # nothing can be sent anywhere but back here. No frame-ancestors:
            # Telegram's web clients show the app in an iframe.
            response.headers["Content-Security-Policy"] = _WEBAPP_CSP
        return response


def _panel_frame_origin() -> str:
    """The owner's admin panel (Medic Accounts, MAP G11): its Shop tab shows this site in a frame (the login screen;
    everything else stays behind the login). PANEL_FRAME_ORIGIN, default https://admin.medicaccounts.app; "off" (or
    anything that isn't a plain https origin) adds nothing."""
    raw = (os.environ.get("PANEL_FRAME_ORIGIN") or "https://admin.medicaccounts.app").strip().rstrip("/")
    return raw if re.fullmatch(r"https://[a-z0-9.-]+(?::\d{1,5})?", raw.lower()) else ""


_WEBAPP_CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self' https://telegram.org",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob:",
    "font-src 'self'",
    # The book bucket too: uploads go from the phone straight to it (book_store).
    "connect-src " + " ".join(["'self'"] + book_store.bucket_origins()),
    "media-src 'self' blob: data:",      # the patient's voice (voice.js)
    "worker-src 'self' blob:",
    "frame-src 'none'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    # Only this site and Telegram's web clients may show the app in a frame
    # (Telegram's phone and desktop apps don't use one): another site can't
    # frame the login form and trick taps onto it.
    "frame-ancestors 'self' https://web.telegram.org https://*.telegram.org"
    + (" " + _panel_frame_origin() if _panel_frame_origin() else ""),
])


class WwwRedirectMiddleware:
    """www.<domain> -> <domain>, same path: the site has one address (and one set of saved logins)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            host = dict(scope.get("headers") or []).get(b"host", b"").decode("latin-1").split(":")[0].lower()
            if host.startswith("www.") and re.fullmatch(r"[a-z0-9.-]{1,253}", host):
                path = scope.get("raw_path") or scope.get("path", "/").encode()
                query = scope.get("query_string") or b""
                location = f"https://{host[4:]}{path.decode('latin-1')}" + (f"?{query.decode('latin-1')}" if query else "")
                await RedirectResponse(location, status_code=301)(scope, receive, send)
                return
        await self.app(scope, receive, send)


app = Starlette(
    routes=routes,
    exception_handlers={HTTPException: _api_error_handler},
    middleware=[
        Middleware(WwwRedirectMiddleware), Middleware(WebappGZipMiddleware), Middleware(AccountLogMiddleware),
        Middleware(BodySizeLimitMiddleware), Middleware(NoCacheStaticMiddleware),
    ],
)
