"""
Medical books only: every book a customer uploads (mini app or chat) is
checked before it reaches their shelf.

  check(pdf_path, filename, title)  the AI reads a sample of the book (the
                                    opening pages -- title page, contents,
                                    preface -- and a few pages from the
                                    middle and end) and decides whether it
                                    is medical / health-science material

A refused book is not added. Its file is set aside (STORAGE_DIR/_refused,
with the lasting copy in the bucket) so the customer can appeal: an appeal
goes to the admins in Telegram with Approve / Keep refused buttons
(appeal_flow.py). Approving puts the book on the customer's shelf exactly
as if it had passed; a refused book that is never appealed is deleted after
REFUSED_KEEP_DAYS.

The check fails open: if the AI can't be reached, or the PDF has no
readable text (a scan), the book is let through rather than blocking a
paying customer over a technical problem.
"""

import json
import logging
import os
import re
import shutil
import threading
import time
import uuid

import book_store
import cost_ledger
from config import SMALL_JOB_MODEL, STORAGE_DIR

logger = logging.getLogger(__name__)

REFUSED_DIR = os.path.join(STORAGE_DIR, "_refused")
_STATE_PATH = os.path.join(STORAGE_DIR, "_admin", "appeals.json")
REFUSED_KEEP_DAYS = 7
MAX_OPEN_APPEALS_PER_USER = 5

_SAMPLE_FIRST_PAGES = 14
_SAMPLE_CHARS_PER_PAGE = 1200
_MIN_TEXT_CHARS = 400

_lock = threading.RLock()
_ID_RE = re.compile(r"[a-f0-9]{12}")


# ---------------------------------------------------------------------
# The check
# ---------------------------------------------------------------------

def _sample_text(pdf_path: str) -> tuple[str, int]:
    """(numbered page excerpts, page count): the opening pages plus a few from the middle and end."""
    import pypdfium2 as pdfium

    from pdf_processor import PDFIUM_LOCK, fast_page_texts

    first = fast_page_texts(pdf_path, 0, _SAMPLE_FIRST_PAGES) or []  # also repairs a file pdfium refuses
    try:
        with PDFIUM_LOCK:
            doc = pdfium.PdfDocument(book_store.ensure_local(pdf_path))
            total = len(doc)
            doc.close()
    except Exception:
        total = len(first)
    picks = {}
    for i, t in enumerate(first):
        picks[i] = t
    for frac in (0.3, 0.5, 0.7, 0.9):
        i = int(total * frac)
        if i >= _SAMPLE_FIRST_PAGES and i < total:
            got = fast_page_texts(pdf_path, i, i + 1) or [""]
            picks[i] = got[0]
    parts = []
    for i in sorted(picks):
        text = re.sub(r"\s+", " ", picks[i] or "").strip()[:_SAMPLE_CHARS_PER_PAGE]
        if text:
            parts.append(f"[PAGE {i + 1}] {text}")
    return "\n".join(parts), total


_SYSTEM = (
    "You check books uploaded to a study app for medical students and clinicians. Only medical and "
    "health-science books are allowed. You see the file name, the title the user gave, and text from "
    "some of its pages.\n\n"
    "ALLOWED (medical = true): anything a medical, nursing, pharmacy, dental, physiotherapy, midwifery, "
    "paramedic or other health-professions student or clinician would study or use -- clinical medicine "
    "and every specialty, surgery, anatomy, physiology, biochemistry, pharmacology, pathology, "
    "microbiology, immunology, genetics as it relates to health, histology, embryology, radiology, "
    "psychiatry and clinical psychology, public health, epidemiology, biostatistics for medicine, "
    "medical ethics and law, nutrition and dietetics, veterinary medicine, exam preparation (USMLE, "
    "PLAB, MRCP, board reviews, MCQ books), clinical guidelines, drug references, atlases, handbooks, "
    "lecture notes and research papers in these fields. When in doubt, or if it is mixed, allow it.\n"
    "REFUSED (medical = false): only books that are clearly not medical -- novels and other fiction, "
    "general non-fiction, business, law (other than medical law), engineering, computing, mathematics, "
    "physics, general chemistry or biology with no health focus, religion, history, self-help, "
    "cookbooks, magazines, school textbooks for other subjects, and so on.\n\n"
    'Reply with ONLY a JSON object: {"medical": true|false, "subject": "<the book\'s subject in a few '
    'words>", "reason": "<one short sentence, written to the user, saying what the book appears to be>", '
    '"book_title": "<the book\'s title as printed on its title page or cover, without edition or author; '
    'empty if you can\'t see it>"}'
)


def check(pdf_path: str, filename: str = "", title: str = "") -> dict:
    """
    {"medical": True/False/None, "subject": str, "reason": str, "pages": n}.
    None = couldn't tell (no text, or the AI failed): the caller lets it through.
    Synchronous: run in a thread.
    """
    try:
        sample, pages = _sample_text(pdf_path)
    except Exception:
        logger.exception("Medical check: couldn't read %s", os.path.basename(pdf_path))
        return {"medical": None, "subject": "", "reason": "unreadable", "pages": 0}
    if len(sample) < _MIN_TEXT_CHARS:
        return {"medical": None, "subject": "", "reason": "no readable text", "pages": pages}

    return judge_sample(sample, pages, filename, title)


def judge_sample(sample: str, pages: int, filename: str = "", title: str = "", model: str | None = None) -> dict:
    """The verdict for a text sample (see check())."""
    from pdf_processor import client

    content = f"File name: {filename}\nTitle given: {title}\nPages: {pages}\n\nPAGE TEXT SAMPLE:\n{sample}"
    try:
        response = client.messages.create(
            model=model or SMALL_JOB_MODEL,
            thinking={"type": "disabled"},
            max_tokens=400,
            system=_SYSTEM,
            messages=[{"role": "user", "content": content}],
        )
        try:
            cost_ledger.record_claude_response("medical_check", response)
        except Exception:
            pass
        raw = "".join(b.text for b in response.content if b.type == "text").strip()
        raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.MULTILINE).strip()
        m = re.search(r"\{.*\}", raw, re.S)
        data = json.loads(m.group(0) if m else raw)
        medical = data.get("medical")
        if not isinstance(medical, bool):
            raise ValueError(f"no verdict: {raw[:200]!r}")
        return {
            "medical": medical,
            "subject": str(data.get("subject") or "")[:120],
            "reason": str(data.get("reason") or "")[:300],
            "book_title": str(data.get("book_title") or "")[:200],
            "pages": pages,
        }
    except Exception as e:
        logger.warning("Medical check failed for %s (%r); letting it through", filename or "a book", e)
        return {"medical": None, "subject": "", "reason": "check failed", "pages": pages}


# ---------------------------------------------------------------------
# Refused books and appeals
# ---------------------------------------------------------------------
# A record: {id, user_id, source ("shelf"|"chat"), filename, title, series,
# volume, pages, size, subject, reason, path, created, status, note,
# appealed_at, decided_at, decided_by}. status: "refused" (just refused),
# "appealed" (waiting for an admin), "approved", "rejected".

def _load() -> dict:
    try:
        with open(_STATE_PATH) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save(data: dict) -> None:
    os.makedirs(os.path.dirname(_STATE_PATH), exist_ok=True)
    tmp = f"{_STATE_PATH}.{uuid.uuid4().hex[:6]}.tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, _STATE_PATH)


def _drop_file(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass
    book_store.delete(path)


def _prune(data: dict) -> None:
    """Refused books nobody appealed, and decided appeals, go after a while."""
    now = time.time()
    for rid, r in list(data.items()):
        age_days = (now - r.get("created", now)) / 86400
        if (r.get("status") == "refused" and age_days > REFUSED_KEEP_DAYS) or (
            r.get("status") in ("approved", "rejected") and age_days > 60
        ):
            if r.get("status") == "refused":
                _drop_file(r.get("path") or "")
            data.pop(rid, None)


MAX_KEPT_REFUSALS_PER_USER = 3


def reopen(rid: str) -> None:
    """Put an approved appeal back to 'appealed' (adding the book failed), so the admin can decide again."""
    with _lock:
        data = _load()
        r = data.get(rid)
        if r is not None and r.get("status") == "approved":
            r["status"] = "appealed"
            _save(data)


def set_aside(user_id: int, src_path: str, *, source: str, filename: str, title: str,
              verdict: dict, series=None, volume=None) -> dict:
    """Move a refused upload out of the way (kept for an appeal). Returns its record. Blocking."""
    rid = uuid.uuid4().hex[:12]
    os.makedirs(REFUSED_DIR, exist_ok=True)
    dest = os.path.join(REFUSED_DIR, f"{rid}.pdf")
    shutil.move(src_path, dest)
    record = {
        "id": rid, "user_id": int(user_id), "source": source, "filename": filename, "title": title,
        "series": series, "volume": volume, "pages": verdict.get("pages") or 0,
        "size": os.path.getsize(dest), "subject": verdict.get("subject") or "",
        "reason": verdict.get("reason") or "", "path": dest, "created": time.time(),
        "status": "refused", "note": "",
    }
    with _lock:
        data = _load()
        _prune(data)
        # At most a few un-appealed refusals kept per user: someone looping
        # non-medical uploads shouldn't fill the storage.
        mine = sorted((r for r in data.values() if r.get("user_id") == int(user_id) and r.get("status") == "refused"),
                      key=lambda r: r.get("created", 0))
        for old in mine[:max(0, len(mine) - (MAX_KEPT_REFUSALS_PER_USER - 1))]:
            if old.get("path"):
                _drop_file(old["path"])
            data.pop(old["id"], None)
        data[rid] = record
        _save(data)
    # The lasting copy goes to the bucket, and the volume doesn't keep it.
    if book_store.upload(dest):
        try:
            os.remove(dest)
        except OSError:
            pass
    logger.info("Refused a non-medical upload by %s: %r (%s)", user_id, title, record["subject"])
    return record


def get(rid: str) -> dict | None:
    if not isinstance(rid, str) or not _ID_RE.fullmatch(rid):
        return None
    with _lock:
        return _load().get(rid)


class AppealError(Exception):
    pass


def appeal(user_id: int, rid: str, note: str = "") -> dict:
    """The customer asks an admin to look again. Returns the record."""
    with _lock:
        data = _load()
        r = data.get(rid) if isinstance(rid, str) else None
        if r is None or r.get("user_id") != int(user_id):
            raise AppealError("This refused upload isn't available anymore. Please upload the book again.")
        if r["status"] == "appealed":
            raise AppealError("You've already sent this book for review. You'll get a message once it's checked.")
        if r["status"] != "refused":
            raise AppealError("This book has already been reviewed.")
        open_count = sum(1 for x in data.values() if x.get("user_id") == int(user_id) and x.get("status") == "appealed")
        if open_count >= MAX_OPEN_APPEALS_PER_USER:
            raise AppealError("You have several books waiting for review already. Please wait for those first.")
        r["status"] = "appealed"
        r["note"] = " ".join(str(note or "").split())[:500]
        r["appealed_at"] = time.time()
        _save(data)
        return dict(r)


def decide(rid: str, approve: bool, admin_id: int) -> dict:
    """An admin's decision. Approve -> the caller adds the book; reject -> its file is deleted."""
    with _lock:
        data = _load()
        r = data.get(rid)
        if r is None:
            raise AppealError("That appeal no longer exists.")
        if r["status"] in ("approved", "rejected"):
            raise AppealError(f"Already decided: {r['status']}.")
        r["status"] = "approved" if approve else "rejected"
        r["decided_at"] = time.time()
        r["decided_by"] = admin_id
        _save(data)
        record = dict(r)
    if not approve:
        _drop_file(record["path"])
    return record


def restore_to(record: dict, dest_dir: str) -> str:
    """The approved book's file, moved into the user's library folder. Returns the new path. Blocking."""
    from paths import unique_path

    src = book_store.ensure_local(record["path"])
    if not os.path.exists(src):
        raise AppealError("The book's file is no longer available.")
    os.makedirs(dest_dir, exist_ok=True)
    from paths import safe_pdf_filename

    dest = unique_path(os.path.join(dest_dir, safe_pdf_filename(record.get("filename") or "book.pdf")))
    shutil.move(src, dest)
    book_store.delete(record["path"])  # the bucket copy under _refused/ ...
    book_store.upload(dest)            # ... and the lasting one under the library
    return dest
