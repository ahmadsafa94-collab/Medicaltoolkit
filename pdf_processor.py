"""
Core logic for AI-assisted chapter splitting of a PDF.

Flow:
1. extract_page_previews()  -> pull a short text snippet from the TOP of each
   page (chapter headings are almost always near the top of the page they
   start on, so we don't need full-page text for detection -- this keeps the
   token count sane even for 400+ page textbooks).
2. detect_chapters()        -> send those previews to Claude, ask for a JSON
   list of {title, start_page}.
3. split_pdf_by_chapters()  -> use pypdf to physically cut the original PDF
   into one file per chapter based on the boundaries Claude found.
"""

import book_store
import json
import logging
import os
import re
import zlib
import threading
import time

import anthropic
import pdfplumber
from pypdf import PdfReader, PdfWriter
from pypdf.filters import ASCII85Decode, ASCIIHexDecode

import content_cache
import cost_ledger
import job_cancel
from model_choice import pick
from config import (
    ANTHROPIC_API_KEY,
    ANTHROPIC_CLIENT_TIMEOUT_SECONDS,
    ANTHROPIC_WORKSPACE_ID,
    CHAPTER_CHECK_MODEL,
    CLAUDE_MODEL,
    MAX_BOOK_PAGES,
    MAX_PAGES_PER_PASS,
)

# Explicit timeout -- the SDK's own default is ~10 minutes, which is far too
# long for a Telegram bot to sit silently on a stalled request. This is one
# half of the fix for uploads that appeared to hang forever; the other half
# is the overall asyncio.wait_for() around process_pdf() in bot.py.
client = anthropic.Anthropic(
    api_key=ANTHROPIC_API_KEY,
    timeout=ANTHROPIC_CLIENT_TIMEOUT_SECONDS,
    # An org-level key (not scoped to a workspace) is refused unless every
    # request names the workspace -- see config.ANTHROPIC_WORKSPACE_ID.
    default_headers={"anthropic-workspace-id": ANTHROPIC_WORKSPACE_ID} if ANTHROPIC_WORKSPACE_ID else None,
)

logger = logging.getLogger(__name__)


class ChapterDetectionError(Exception):
    pass


def count_pages(pdf_path: str) -> int:
    """Cheap page count via pypdf (no text extraction) for an early cap check."""
    return len(PdfReader(book_store.ensure_local(pdf_path)).pages)


# A page's drawing instructions, decompressed. Real pages are kilobytes to a
# few megabytes; a "decompression bomb" -- a 22 KB file whose one page
# inflates to gigabytes of instructions -- took 50 s of CPU and 2.5 GB of
# memory in text extraction and could take the whole bot down. Every page's
# content (and the drawings it reuses) is inflated here with a hard cap
# first, so such a file is refused before anything parses it.
#
# Two levels. A real textbook page full of vector diagrams can pass 24 MB, so
# such a "heavy" page is accepted -- the book stays usable -- and only its
# text extraction is skipped (it isn't searchable; the reader still draws it
# with pdfium). Past 512 MB a page is treated as a bomb and the file refused.
_MAX_PAGE_CONTENT_BYTES = 24 * 1024 * 1024    # heavy: text extraction skips the page
_BOMB_PAGE_BYTES = 512 * 1024 * 1024          # bomb: the whole file is refused
_INFLATE_CHUNK = 8 * 1024 * 1024
_BOMB = ChapterDetectionError(
    "This PDF has a page with an abnormally large amount of drawing data and can't be processed safely. "
    "Try printing it to a new PDF and sending that."
)


def _inflated_size(stream, budget: int) -> int:
    """Bytes the stream inflates to, counting at most budget + 1 (so a bomb is never inflated in full)."""
    filters = stream.get("/Filter")
    filters = list(filters) if isinstance(filters, list) else ([filters] if filters else [])
    data = getattr(stream, "_data", b"") or b""
    # Text encodings in front of the compression (ASCII85, hex) only ever
    # shrink the data, so they are undone in full; the compression itself is
    # inflated with the cap. ("<ASCII85><Flate>" hid a bomb from a first-filter-only check.)
    for f in filters:
        if f in ("/ASCII85Decode", "/A85"):
            data = ASCII85Decode.decode(data)
        elif f in ("/ASCIIHexDecode", "/AHx"):
            data = ASCIIHexDecode.decode(data)
        elif f in ("/FlateDecode", "/Fl"):
            # Counted in 8 MB pieces, so even a bomb never needs more memory than that.
            d = zlib.decompressobj()
            total = 0
            chunk = d.decompress(data, _INFLATE_CHUNK)
            while True:
                total += len(chunk)
                if total > budget:
                    return budget + 1
                if not d.unconsumed_tail:
                    return total
                chunk = d.decompress(d.unconsumed_tail, _INFLATE_CHUNK)
        else:
            break  # a filter text extraction rarely meets: counted at its stored size
    return len(data)


def _check_content_streams(reader) -> set[int]:
    """Indices of heavy pages (text extraction skips them); raises _BOMB for a page past _BOMB_PAGE_BYTES."""
    heavy = set()
    for index, page in enumerate(reader.pages):
        try:
            budget = _BOMB_PAGE_BYTES
            pending = []
            contents = page.get("/Contents")
            if contents is not None:
                contents = contents.get_object()
                pending.extend(contents if isinstance(contents, list) else [contents])
            # Form XObjects: reusable drawings the page's text extraction also walks into.
            seen = set()
            resources = page.get("/Resources")
            xobjects = resources.get_object().get("/XObject") if resources is not None else None
            stack = [xobjects] if xobjects is not None else []
            while stack and len(seen) < 500:
                xo = stack.pop().get_object()
                for ref in xo.values():
                    obj = ref.get_object()
                    if id(obj) in seen or obj.get("/Subtype") != "/Form":
                        continue
                    seen.add(id(obj))
                    pending.append(obj)
                    inner = obj.get("/Resources")
                    inner_xo = inner.get_object().get("/XObject") if inner is not None else None
                    if inner_xo is not None:
                        stack.append(inner_xo)
            for ref in pending:
                budget -= _inflated_size(ref.get_object(), budget)
                if budget < 0:
                    raise _BOMB
            if _BOMB_PAGE_BYTES - budget > _MAX_PAGE_CONTENT_BYTES:
                heavy.add(index)
        except ChapterDetectionError:
            raise
        except Exception:
            continue  # an odd structure is not a reason to refuse an otherwise readable book
    return heavy


_heavy_cache: dict[tuple, frozenset] = {}


def heavy_pages(pdf_path: str) -> frozenset:
    """Pages (0-based) whose text extraction is skipped -- see _MAX_PAGE_CONTENT_BYTES. Cached per file version."""
    path = book_store.ensure_local(pdf_path)
    try:
        st = os.stat(path)
        key = (os.path.realpath(path), st.st_mtime, st.st_size)
    except OSError:
        return frozenset()
    if key not in _heavy_cache:
        try:
            _heavy_cache[key] = frozenset(_check_content_streams(PdfReader(path)))
        except ChapterDetectionError:
            raise
        except Exception:
            _heavy_cache[key] = frozenset()
        if len(_heavy_cache) > 200:
            _heavy_cache.pop(next(iter(_heavy_cache)))
    return _heavy_cache[key]


# pdfium (C) is not thread-safe, and several books can be read at once
# (indexing, covers, the reader's search): every pdfium call holds this.
# Pages are read one lock-hold at a time, so books still interleave.
PDFIUM_LOCK = threading.RLock()
_repair_lock = threading.Lock()  # one qpdf rewrite at a time: they are big


def _pdfium_opens(path: str) -> bool:
    import pypdfium2 as pdfium

    try:
        with PDFIUM_LOCK:
            pdfium.PdfDocument(path).close()
        return True
    except Exception:
        return False


def _repair_in_place(path: str) -> bool:
    """
    Rewrite a PDF that pdfium refuses ("Data format error": junk before the
    header, a broken cross-reference table, a missing trailer -- common in
    books passed around online) with qpdf, which rebuilds those structures.
    Pages and their content are copied untouched, so page numbers, chapters
    and highlights stay valid. The fixed file replaces the original (and its
    bucket copy), so the repair happens once per book.
    """
    import pikepdf
    import pypdfium2 as pdfium

    with _repair_lock:
        if _pdfium_opens(path):  # another thread repaired it meanwhile
            return True
        tmp = path + ".repair.tmp"
        started = time.monotonic()
        try:
            with pikepdf.open(path) as src:
                pages = len(src.pages)
                src.save(tmp)
            with PDFIUM_LOCK:
                doc = pdfium.PdfDocument(tmp)
                fixed_pages = len(doc)
                doc.close()
            if fixed_pages != pages:
                raise ValueError(f"page count changed {pages} -> {fixed_pages}")
            os.replace(tmp, path)
        except Exception as e:
            logger.warning("Couldn't repair %s for pdfium: %r", os.path.basename(path), e)
            try:
                os.remove(tmp)
            except OSError:
                pass
            return False
    logger.info("Repaired %s for pdfium (%d pages, %.0fs)", os.path.basename(path), pages, time.monotonic() - started)
    threading.Thread(target=book_store.upload, args=(path,), daemon=True).start()
    return True


# pdfium gives a hyphen at the end of a line as U+FFFE: "addi\ufffetional". Browsers draw that as a box in the middle of
# the word, and a search for the word misses it. Most of them only split a word, so the halves are joined; the hyphen
# is kept where it belongs to the word: beside a number or a capital, or before one of these (in Harrison's, joining
# is right for about 94% of them and this brings it above 98%).
LINE_HYPHEN = "\ufffe"
_AFTER_REAL_HYPHEN = frozenset("""
    absorbed accessing acid acquired acting activated activating adjusted administered allergic altitude analysis
    angiotensin appearing applied appropriate approved arm assisted associated avibactam barr based behavioral being
    binding blind blood bone borne bound bowel brown called cause causing cell centered chain choice clavulanate
    cleared coated collected colored complex conditioned consuming containing controlled converting cost course
    cycle daily danlos day defined degree density dependent derived diastolic differentiated dimensional directed
    dose driven drug duration dwelling effective effectiveness encoded energy enhanced enhancing experienced exposed
    exposure factor feeding free generation glucose grade group growing guided half hiv hodgkin hour income
    independent induced inducible inducing infected inflammatory intensity jakob johnson language lasting layer
    level life like limited limiting linked lived living lowering making matched mediated metabolizing modifying
    molecule month mutant mutated needle negative normal old onset organ package pituitary positive potency
    predominant presenting prevalence preventable producing progestin promoting quadrant quality reactive receptor
    reducing related release releasing relebactam reported resistant resolution responsive restricted rich risk
    saharan scale secreting segment selected sensing sensitive shaped sharing sided smx soluble sparing specific
    spectrum stage stained state stimulated stimulating strand sulbactam sulfamethoxazole suppressor surface
    susceptible sustaining tazobactam term terminal thickness third thirds threatening tissue transmitted treated
    trimester tuberculosis up uremic vaborbactam valve vessel void volume wake wave week year zoster
""".split())


def join_split_words(text: str) -> str:
    """The text with pdfium's line-end marks taken out: "addi\ufffetional" -> "additional", "long\ufffeterm" -> "long-term"."""
    if LINE_HYPHEN not in text:
        return text

    def put(m):
        before, after = m.group(1), m.group(2)
        if not before or not after:
            return before
        real = (before[-1].isdigit() or after[0].isdigit() or after.lower() in _AFTER_REAL_HYPHEN
                or after[0].isupper() and (before[-1].islower() or not after.isupper())
                or len(before) == 2 and before.isupper() and after.islower())   # "HLA-matched"
        return before + ("-" if real else "")

    # The second half is only looked at, so that a word split twice is handled both times.
    return re.sub(r"(\w{0,2})\ufffe\s*(?=(\w*))", put, text)


def fast_page_texts(pdf_path: str, first: int = 0, last: int | None = None, progress_cb=None, every: int = 25) -> list[str] | None:
    """
    Pages first..last-1 as text, read with pdfium (Chrome's PDF engine, in C).
    pdfplumber (pure Python) read big books at a page every few seconds on a
    single core -- a 4,000-page textbook took hours, with memory climbing;
    pdfium does the same in minutes and lets go of each page at once. Heavy
    pages (see _MAX_PAGE_CONTENT_BYTES) come back empty. A file pdfium refuses
    is repaired first; None only if even that fails, so the caller can fall
    back to pdfplumber.
    """
    import pypdfium2 as pdfium

    path = book_store.ensure_local(pdf_path)
    if not _pdfium_opens(path):
        logger.info("pdfium couldn't open %s; repairing it", os.path.basename(path))
        if not _repair_in_place(path):
            logger.info("Repair failed for %s; using pdfplumber", os.path.basename(path))
            return None
    heavy = heavy_pages(path)
    with PDFIUM_LOCK:
        doc = pdfium.PdfDocument(path)
    out = []
    try:
        total = len(doc)
        end = total if last is None else min(last, total)
        for i in range(max(0, first), end):
            job_cancel.check()
            text = ""
            if i not in heavy:
                try:
                    with PDFIUM_LOCK:
                        page = doc[i]
                        tp = page.get_textpage()
                        text = tp.get_text_range() or ""
                        tp.close()
                        page.close()
                except Exception:
                    text = ""  # one unreadable page doesn't stop the book
            out.append(join_split_words(text.replace("\r\n", "\n").replace("\r", "\n")))
            if progress_cb and ((i - first) % every == 0 or i == end - 1):
                try:
                    progress_cb(i - first + 1, end - first)
                except Exception:
                    pass
    finally:
        with PDFIUM_LOCK:
            doc.close()
    return out


def page_text(page, index: int, heavy) -> str:
    """A page's text, or "" for a heavy page (too much drawing data to parse safely)."""
    if index in heavy:
        return ""
    return page.extract_text() or ""


def open_check(pdf_path: str) -> int:
    """
    Page count, or a ChapterDetectionError a user can act on. pypdf's own
    errors for a password-protected or damaged file ("File has not been
    decrypted", "EOF marker not found") used to reach users verbatim.
    """
    locked = ChapterDetectionError(
        "This PDF is password-protected. Remove the password (e.g. print it to a new PDF) and send it again."
    )
    try:
        reader = PdfReader(book_store.ensure_local(pdf_path))
        if reader.is_encrypted:
            # Many PDFs are "encrypted" with an empty password only to block
            # editing; those open fine. A real password cannot be guessed.
            try:
                ok = reader.decrypt("")
            except Exception:
                raise locked
            if not ok:
                raise locked
        heavy = _check_content_streams(reader)
        if heavy:
            logger.info("%s: %d page(s) with very heavy drawings; their text is skipped", os.path.basename(pdf_path), len(heavy))
        return len(reader.pages)
    except ChapterDetectionError:
        raise
    except Exception:
        raise ChapterDetectionError("This file couldn't be opened as a PDF -- it may be damaged. Try exporting it again.")


# A page "has text" with at least this many extracted characters. A scanned
# book (photos of pages) extracts as empty or a few stray glyphs per page.
_MIN_TEXT_CHARS_PER_PAGE = 40
_MIN_TEXT_PAGE_FRACTION = 0.10


def extract_page_previews(pdf_path: str, chars_per_page: int = 350, progress_cb=None) -> list[str]:
    """
    Return a list where index i is a short text preview of page i+1.

    progress_cb, if given, is a plain SYNCHRONOUS callable(pages_done, total_pages)
    invoked every 10 pages. This runs inside a worker thread (see bot.py's
    asyncio.to_thread call), so it must not touch asyncio/Telegram directly --
    callers relay it back to the event loop themselves (e.g. via
    loop.call_soon_threadsafe). pdfplumber's per-page extraction can be slow
    on complex/image-heavy pages, and without this a long book gives the user
    zero feedback for minutes at a time.
    """
    fast = fast_page_texts(pdf_path, progress_cb=progress_cb, every=10)
    if fast is not None:
        return [re.sub(r"\s+", " ", t).strip()[:chars_per_page] for t in fast]
    previews = []
    heavy = heavy_pages(pdf_path)
    with pdfplumber.open(book_store.ensure_local(pdf_path)) as pdf:
        total = len(pdf.pages)
        for i, page in enumerate(pdf.pages):
            text = page_text(page, i, heavy)
            text = re.sub(r"\s+", " ", text).strip()
            previews.append(text[:chars_per_page])
            page.close()  # release this page's parsed objects; see pdf_qa.extract_full_page_text
            if progress_cb and (i % 10 == 0 or i == total - 1):
                try:
                    progress_cb(i + 1, total)
                except Exception:
                    pass  # a broken progress callback should never abort extraction itself
    return previews


_MIN_REFUSAL_WINDOW = 40  # pages; see the refusal case in _detect_window


def _detect_window(previews: list[str], start: int, end: int, total: int) -> list[dict]:
    """One AI pass over pages start+1..end (0-based slice bounds). Returns raw, unvalidated entries."""
    numbered_text = "\n".join(f"[PAGE {i + 1}] {previews[i]}" for i in range(start, end))
    whole_book = start == 0 and end == total

    system_prompt = (
        "You are analyzing the first ~350 characters of every page of a "
        "medical textbook PDF to find where each chapter begins. "
        "Identify real chapters (e.g. 'Chapter 1: Mood Disorders'), not "
        "front matter like table of contents, preface, or index, and not "
        "sub-sections within a chapter. "
        "Respond with ONLY a JSON array, no markdown fences, no preamble. "
        'Format: [{"title": "Chapter 1: Mood Disorders", "start_page": 12}, ...] '
        "start_page must be the page number shown in [PAGE N] where that "
        "chapter's heading first appears. "
    )
    if whole_book:
        system_prompt += (
            "If you cannot find clear chapter breaks, return a single entry covering the whole "
            "document starting at page 1."
        )
    else:
        system_prompt += (
            f"You are seeing pages {start + 1}-{end} of a {total}-page book; the rest is analyzed "
            "separately. List only chapters whose heading appears on one of THESE pages, and return "
            "an empty array [] if none starts here."
        )

    # One retry: an unparseable reply is usually a one-off, and failing the
    # whole upload over it is worse than a second call.
    for attempt in range(2):
        job_cancel.check()
        response = client.messages.create(
            model=pick(CLAUDE_MODEL),
            max_tokens=8000,
            thinking={"type": "disabled"},
            system=system_prompt,
            messages=[{"role": "user", "content": numbered_text}],
        )
        try:
            cost_ledger.record_claude_response("chapter_split", response)
        except Exception:
            pass  # cost logging must never break chapter detection itself

        if response.stop_reason == "refusal":
            # A safety filter tripped on something in these pages (drug
            # doses, toxicology...), not a bad reply: asking again sends the
            # same pages. Halve the window instead, so the pages that trip it
            # end up in as small a slice as possible; a small slice that
            # still trips it just contributes no chapter starts.
            if end - start <= _MIN_REFUSAL_WINDOW:
                logger.warning("Chapter split refused for pages %d-%d; treating them as no new chapter", start + 1, end)
                return []
            mid = (start + end) // 2
            logger.warning("Chapter split refused for pages %d-%d; retrying in halves", start + 1, end)
            found = _detect_window(previews, start, mid, total) + _detect_window(previews, mid, end, total)
            if whole_book and not found:
                return [{"title": "Full document", "start_page": 1}]
            return found
        raw = "".join(block.text for block in response.content if block.type == "text").strip()
        raw = re.sub(r"^```json|```$", "", raw.strip(), flags=re.MULTILINE).strip()
        try:
            chapters = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning(
                "Chapter split reply was not JSON (attempt %d, stop=%s): %r", attempt + 1, response.stop_reason, raw[:500]
            )
            continue
        if not isinstance(chapters, list) or (whole_book and not chapters):
            raise ChapterDetectionError("The AI returned no chapters. Please send the PDF again.")
        # A window may only name its own pages; anything else is a
        # hallucinated boundary that would collide with another window's.
        return [
            ch for ch in chapters
            if not (isinstance(ch, dict) and isinstance(ch.get("start_page"), int)
                    and not isinstance(ch.get("start_page"), bool)
                    and not (start < ch["start_page"] <= end))
        ]
    raise ChapterDetectionError("The AI's chapter list came back unreadable. Please send the PDF again.")


def _credits_left_or_stop() -> None:
    """Between the windows of a long book: stop once the uploader's plan has no credits left (each window is an AI
    call of up to MAX_PAGES_PER_PASS pages; a very long book must not run on far past an empty balance)."""
    import subscriptions  # lazy: subscriptions doesn't import this module, but keep the graph flat
    user_id = cost_ledger.current_user.get()
    if user_id is None:
        return
    try:
        subscriptions.require_credits(user_id)
    except subscriptions.CreditsExhausted as e:
        raise ChapterDetectionError(str(e))


def detect_chapters(previews: list[str]) -> list[dict]:
    """
    Ask Claude to find chapter boundaries from page previews.
    Returns a list of dicts: [{"title": str, "start_page": int}, ...]
    start_page is 1-indexed and refers to the ORIGINAL pdf page numbers.

    Raises ChapterDetectionError if the page cap is exceeded, if Claude's
    response can't be parsed, or if it's structurally malformed (missing
    fields, non-integer/out-of-range start_page). A repeated start_page
    keeps only its first entry.
    """
    if len(previews) > MAX_BOOK_PAGES:
        raise ChapterDetectionError(
            f"This PDF has {len(previews)} pages; the limit is {MAX_BOOK_PAGES}. "
            "Split it into parts first and send those."
        )
    with_text = sum(1 for p in previews if len(p) >= _MIN_TEXT_CHARS_PER_PAGE)
    if previews and with_text < max(1, len(previews) * _MIN_TEXT_PAGE_FRACTION):
        # Checked before the AI call: a scanned book has nothing to find
        # chapters in, and sending hundreds of empty "[PAGE n]" lines to the
        # model only produced a bogus one-chapter split at full cost.
        raise ChapterDetectionError(
            "This PDF looks like a scan (pictures of pages, no selectable text), so its text can't be "
            "read. Run it through an OCR tool first (e.g. Adobe Scan, or \"Make searchable\" in most "
            "PDF apps) and send the result."
        )

    # A long book is read in windows of MAX_PAGES_PER_PASS pages, one AI
    # call each, and the chapter lists are merged. Pages keep their real
    # numbers in every window, so the merged list needs no re-mapping. A
    # book that fits one window takes exactly the single call it always did.
    total = len(previews)
    chapters = []
    for start in range(0, total, MAX_PAGES_PER_PASS):
        if start:
            _credits_left_or_stop()
        chapters.extend(_detect_window(previews, start, min(start + MAX_PAGES_PER_PASS, total), total))
    if not chapters:
        chapters = [{"title": "Full document", "start_page": 1}]

    for ch in chapters:
        if not isinstance(ch, dict) or "title" not in ch or "start_page" not in ch:
            raise ChapterDetectionError("The AI's chapter list was malformed. Please send the PDF again.")
        # start_page must be a real page number, not a bool, string, float,
        # or anything else -- letting a bad type through here would only
        # surface later as a confusing TypeError from sort()/arithmetic in
        # split_pdf_by_chapters.
        if isinstance(ch["start_page"], bool) or not isinstance(ch["start_page"], int) or ch["start_page"] < 1:
            raise ChapterDetectionError("The AI's chapter list was malformed. Please send the PDF again.")
        if ch["start_page"] > len(previews):
            raise ChapterDetectionError(
                f"Chapter '{ch.get('title')}' has start_page {ch['start_page']}, "
                f"beyond the document's {len(previews)} pages."
            )

    chapters.sort(key=lambda c: c["start_page"])

    # Duplicate start_page values would make split_pdf_by_chapters collapse
    # the earlier chapter to a bogus 1-page stub. In a long book one repeated
    # heading (e.g. a part title and its first chapter on the same page) is
    # normal, and throwing away hundreds of good boundaries over it is worse:
    # keep the first entry for each page.
    seen, unique = set(), []
    for ch in chapters:
        if ch["start_page"] in seen:
            logger.info("Dropping a second chapter starting on page %d (%r)", ch["start_page"], ch.get("title"))
            continue
        seen.add(ch["start_page"])
        unique.append(ch)
    chapters = unique

    return chapters


def compute_chapter_ranges(chapters: list[dict], total_pages: int) -> list[dict]:
    """
    Given Claude's raw chapter list ({"title","start_page"}, already sorted
    and validated by detect_chapters) and the document's total page count,
    return the same chapters with an added "end_page" (1-indexed, inclusive).

    This is the same boundary math split_pdf_by_chapters uses to decide
    where to cut each output file, but exposed standalone so a caller that
    only needs the METADATA -- e.g. the Book Shelf mini app, which keeps
    chapter boundaries in library.py rather than physically splitting the
    book into one file per chapter -- doesn't have to write any files just
    to know where each chapter ends.
    """
    result = []
    for idx, chapter in enumerate(chapters):
        start = chapter["start_page"]
        end = chapters[idx + 1]["start_page"] - 1 if idx + 1 < len(chapters) else total_pages
        end = max(start, min(end, total_pages))
        result.append({"title": chapter["title"], "start_page": start, "end_page": end})
    return result


def split_pdf_by_chapters(pdf_path: str, chapters: list[dict], output_dir: str) -> list[str]:
    """
    Physically split the PDF into one file per chapter.
    Returns list of output file paths, in chapter order.
    """
    os.makedirs(output_dir, exist_ok=True)
    reader = PdfReader(book_store.ensure_local(pdf_path))
    total_pages = len(reader.pages)
    ranges = compute_chapter_ranges(chapters, total_pages)

    output_paths = []
    for idx, chapter in enumerate(ranges):
        job_cancel.check()
        start = chapter["start_page"] - 1  # to 0-indexed
        end = chapter["end_page"]  # end_page is inclusive/1-indexed, which is exactly the exclusive 0-indexed bound
        start = max(0, min(start, total_pages - 1))
        end = max(start + 1, min(end, total_pages))

        writer = PdfWriter()
        for page_num in range(start, end):
            writer.add_page(reader.pages[page_num])

        safe_title = re.sub(r"[^\w\s-]", "", chapter["title"]).strip().replace(" ", "_")[:60]
        filename = f"{idx + 1:02d}_{safe_title or 'chapter'}.pdf"
        out_path = os.path.join(output_dir, filename)

        with open(out_path, "wb") as f:
            writer.write(f)

        output_paths.append(out_path)

    return output_paths


def process_pdf(pdf_path: str, output_dir: str, progress_cb=None) -> tuple[list[dict], list[str]]:
    """
    Convenience wrapper: full pipeline from PDF path to split chapter files.
    progress_cb: see extract_page_previews -- forwarded through unchanged.
    """
    # Check the page cap with a cheap pypdf page count BEFORE running the
    # much more expensive full-text extraction over every page -- no point
    # paying that cost on a PDF we're about to reject anyway.
    page_count = open_check(pdf_path)
    if page_count > MAX_BOOK_PAGES:
        raise ChapterDetectionError(
            f"This PDF has {page_count} pages; the limit is {MAX_BOOK_PAGES}. "
            "Split it into parts first and send those."
        )

    chapters = detect_chapters_cached(pdf_path, progress_cb)
    output_paths = split_pdf_by_chapters(pdf_path, chapters, output_dir)
    return chapters, output_paths


def detect_chapters_cached(pdf_path: str, progress_cb=None) -> list[dict]:
    """
    detect_chapters for a file, reusing the result for a byte-identical file
    seen before (content_cache.py) -- a repeat upload of the same textbook
    then costs no AI call and skips the slow page-by-page read entirely.
    """
    digest = None
    try:
        digest = content_cache.file_sha256(pdf_path)
        cached = content_cache.get_chapters(digest)
        if cached:
            logger.info("Reused cached chapters %s for %s", digest[:12], os.path.basename(pdf_path))
            return cached
    except Exception:
        logger.exception("Chapter cache lookup failed (detecting normally)")
    previews = extract_page_previews(pdf_path, progress_cb=progress_cb)
    chapters = None
    if len(previews) <= MAX_BOOK_PAGES and not _looks_scanned(previews):
        try:
            chapters = chapters_from_bookmarks(pdf_path, previews)
        except Exception:
            logger.exception("Bookmark chapters failed for %s (detecting with the AI)", os.path.basename(pdf_path))
            chapters = None
    if chapters:
        logger.info("Chapters from bookmarks for %s: %d", os.path.basename(pdf_path), len(chapters))
    else:
        chapters = detect_chapters(previews)
    if digest:
        content_cache.put_chapters(digest, chapters)
    return chapters



# ---------------------------------------------------------------------
# Chapters from the PDF's own bookmarks
# ---------------------------------------------------------------------
# Most published textbooks carry an outline (bookmarks) naming every chapter
# and the page it starts on. Reading it costs nothing; a small model then
# checks each bookmark against the top of its page, drops front matter and
# part headings, and catches outlines that point at the wrong pages. Only a
# book without usable bookmarks pays for full AI detection.

_CHAPTERISH_RE = re.compile(r"^\s*(chapter|chap\.?|ch\.)\s*[\dIVXLC]+\b|^\s*\d{1,3}\s*[.:)\-\u2013\u2014]?\s+[A-Za-z]", re.I)
_CHECK_BATCH = 400          # bookmarks per check call
_MAX_CANDIDATES = 1200      # a real book has far fewer chapters; a crafted outline with thousands would buy dozens of AI calls


def _looks_scanned(previews: list[str]) -> bool:
    with_text = sum(1 for p in previews if len(p) >= _MIN_TEXT_CHARS_PER_PAGE)
    return bool(previews) and with_text < max(1, len(previews) * _MIN_TEXT_PAGE_FRACTION)


def _outline_entries(pdf_path: str) -> list[tuple[int, str, int]]:
    """Every bookmark as (depth, title, 1-based page). [] when the PDF has none or they can't be read."""
    reader = PdfReader(book_store.ensure_local(pdf_path))
    if reader.is_encrypted:
        reader.decrypt("")
    out = []

    def walk(items, depth):
        for item in items:
            if isinstance(item, list):
                walk(item, depth + 1)
                continue
            try:
                page = reader.get_destination_page_number(item)
            except Exception:
                continue
            title = re.sub(r"\s+", " ", str(getattr(item, "title", "") or "")).strip()
            if title and page is not None and page >= 0:
                out.append((depth, title[:200], page + 1))

    try:
        walk(reader.outline or [], 0)
    except Exception:
        logger.info("Unreadable outline in %s", os.path.basename(pdf_path))
        return []
    return out


def bookmark_candidates(pdf_path: str, total_pages: int) -> list[list[dict]]:
    """
    Sets of bookmarks that may be the book's chapters, most likely first, each
    in page order. Chapters are often nested under parts or sections,
    sometimes at different depths in one book, so entries titled like a
    chapter ("Chapter 12 ...", "12. ...") are taken from every depth; then the
    top level, then the next one down (for an outline whose top level is
    only part headings).
    """
    entries = [e for e in _outline_entries(pdf_path) if 1 <= e[2] <= total_pages]
    options = []
    chapterish = [e for e in entries if _CHAPTERISH_RE.match(e[1])]
    if len(chapterish) >= 3:
        options.append(chapterish)
    for depth in (0, 1, 2):
        level = [e for e in entries if e[0] == depth]
        if len(level) >= 3:
            options.append(level)
    out = []
    for picked in options:
        seen, chs = set(), []
        for _, title, page in sorted(picked, key=lambda e: e[2]):
            if page not in seen:
                seen.add(page)
                chs.append({"title": title, "start_page": page})
        if 2 <= len(chs) <= _MAX_CANDIDATES and chs not in out:
            out.append(chs)
    return out[:3]


def _check_batch(batch: list[dict], offset: int, previews: list[str]) -> dict | None:
    """One CHAPTER_CHECK_MODEL call over bookmarks offset.. -> {"drop": entry numbers that aren't chapters} or None."""
    lines = []
    for i, ch in enumerate(batch):
        p = ch["start_page"]
        nxt = previews[p][:120] if p < len(previews) else ""
        lines.append(f"[{offset + i}] BOOKMARK: {ch['title']}\n  PAGE {p}: {previews[p - 1][:300]}\n  NEXT PAGE: {nxt}")
    system = (
        "You check a medical textbook PDF's bookmarks before they are used as its chapter list. Each entry "
        "gives a bookmark title, the start of the page it points to, and the start of the following page.\n"
        'Return ONLY a JSON object, no markdown: {"drop": [...]} with the numbers of the entries that are '
        "not chapters: cover, title page, copyright, contents, preface, foreword, acknowledgements, "
        "contributors, abbreviations, index, appendix lists, answer keys, part/section/unit headings that "
        "only group chapters, and sub-sections inside a chapter (e.g. Introduction, Summary, References, "
        "Case study, '1.2 ...'). Keep every real chapter, numbered or not; when unsure, keep it. Page text "
        "may be empty, garbled, or not show the heading (a picture page): then judge by the title alone."
    )
    job_cancel.check()
    response = client.messages.create(
        model=pick(CHAPTER_CHECK_MODEL),
        max_tokens=4000,
        thinking={"type": "disabled"},
        system=system,
        messages=[{"role": "user", "content": "\n".join(lines)}],
    )
    try:
        cost_ledger.record_claude_response("chapter_bookmarks", response)
    except Exception:
        pass
    if response.stop_reason in ("refusal", "max_tokens"):
        return None
    raw = "".join(b.text for b in response.content if b.type == "text").strip()
    raw = re.sub(r"^```json|```$", "", raw, flags=re.MULTILINE).strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    clean = lambda key: {i for i in data.get(key) or [] if isinstance(i, int) and not isinstance(i, bool)}
    return {"drop": clean("drop")}


def chapters_from_bookmarks(pdf_path: str, previews: list[str]) -> list[dict] | None:
    """
    The chapter list from the PDF's bookmarks, checked against its pages, or
    None when there are no usable bookmarks or they don't match the pages
    (the caller then runs full detection).
    """
    for candidates in bookmark_candidates(pdf_path, len(previews)):
        chapters = _checked(pdf_path, candidates, previews)
        # Mostly dropped (e.g. the top level was only part headings): try the next set.
        if chapters and len(chapters) >= max(3, len(candidates) // 3):
            return chapters
    return None


def _checked(pdf_path: str, candidates: list[dict], previews: list[str]) -> list[dict] | None:
    # A bookmark's page is taken as it is. The check model used to be asked
    # which bookmarks don't match their page or belong one page on, but its
    # answers changed from run to run (MGH: 0 of 54 one day, 45 of 61 the
    # next) and its one-page moves were wrong (Beck: the chapter opener has
    # no title in its text, the next page has it as a running head). The page
    # text can't settle it either -- openers are often pictures -- so the
    # match rate is only logged; what rejects an outline is its numbering.
    judged = [m for m in (_title_on_page(c["title"], c["start_page"], previews) for c in candidates) if m is not None]
    if judged:
        logger.info("Bookmarks of %s: %d of %d titles found near their page",
                    os.path.basename(pdf_path), judged.count(True), len(judged))
    drop = set()
    for off in range(0, len(candidates), _CHECK_BATCH):
        result = _check_batch(candidates[off:off + _CHECK_BATCH], off, previews)
        if result is None:
            logger.info("Bookmark check gave no usable answer for %s", os.path.basename(pdf_path))
            return None
        drop |= result["drop"]
    # The check model also dropped real chapters, differently each run
    # (Synopsis 22-33, Stahl's chapter 13). In an outline of numbered
    # chapters it may only drop what isn't one: a numbered title that isn't
    # front/back matter or a part heading is kept whatever it says. (Keeping
    # every title found on its page as well let cover pages, "Contributing
    # Authors" and "Video Contents" through, so unnumbered outlines -- drug
    # guides -- stay with the model's answer.)
    numbered = sum(1 for c in candidates if _chapter_no(c["title"]) is not None)
    if numbered >= 3 and numbered >= 0.6 * len(candidates):
        drop = {i for i in drop if i < len(candidates) and not _plainly_chapter(candidates[i])}
    seen, chapters = set(), []
    for i, ch in enumerate(candidates):
        if i in drop:
            continue
        page = ch["start_page"]
        if page not in seen:
            seen.add(page)
            chapters.append({"title": ch["title"], "start_page": page})
    chapters.sort(key=lambda c: c["start_page"])
    chapters = _restore_numbered(chapters, [c for i, c in enumerate(candidates) if i in drop])
    if len(chapters) < 2:
        return None
    problem = _numbering_problem(chapters)
    if problem:
        logger.info("Bookmarks of %s rejected: %s", os.path.basename(pdf_path), problem)
        return None
    return chapters


def _title_words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z]{4,}", text.lower()) if w not in ("chapter", "with", "from", "that", "this")]


def _title_on_page(title: str, page: int, previews: list[str]) -> bool | None:
    """
    Do the bookmark title's words appear at the top of its page, or of the
    page before or after (a chapter opener is often a picture or drop-cap page
    whose title isn't in the text, with the title as the next page's running
    head)? None when there is nothing to judge by: a title without real
    words, or pages without text.
    """
    words = _title_words(title)[:5]
    near = " ".join(previews[i] for i in (page - 2, page - 1, page) if 0 <= i < len(previews)).lower()
    if not words or len(near) < 60:
        return None
    return sum(w in near for w in words) >= (len(words) + 1) // 2


# "12 Mood disorders", "Chapter 12: ...", "12. ..." -- not "12.3 Lithium" (a section).
_CHAPTER_NO_RE = re.compile(r"^\s*(?:chapter|chap\.?|ch\.)?\s*(\d{1,3})(?:\s*[.:)\-–—]\s*|\s+)(?=[^\d\s])", re.I)
# The leading number of any numbered title, sections included ("21.10.7 ..." -> 21):
# what the numbering check judges, so an outline of sections reads as repeats.
_LEAD_NO_RE = re.compile(r"^\s*(?:chapter|chap\.?|ch\.)?\s*(\d{1,3})(?:\s*[.:)\-–—]\s*|\s+)(?=\S)", re.I)
_NOT_CHAPTER_RE = re.compile(
    r"^\s*(cover|title page|half title|copyright|dedication|contents|table of contents|preface|foreword|"
    r"acknowledg|about the (author|editor)|contribut|abbreviations|list of |index|glossary|appendi|cme |video|"
    r"inside (front|back) cover|how to (use|make)|suggested reading|"
    r"references|bibliography|further reading|introduction$|summary$|answers?\b|part\b|section\b|unit\b|volume\b)",
    re.I,
)


def _plainly_chapter(ch: dict) -> bool:
    title = ch["title"]
    if _NOT_CHAPTER_RE.match(title) or title.isupper() and len(title) > 12:
        return False  # all-caps titles are usually part headings ("1 - THE PRACTICE OF MEDICINE")
    return _chapter_no(title) is not None


def _chapter_no(title: str) -> int | None:
    m = _CHAPTER_NO_RE.match(title)
    return int(m.group(1)) if m else None


def _restore_numbered(chapters: list[dict], removed: list[dict]) -> list[dict]:
    """
    Puts back bookmarks the check dropped that are plainly numbered chapters
    filling a gap in the numbering, in page order between their neighbours
    ("Chapter 11" between chapters 10 and 12). The check model sometimes drops
    a real chapter (Beck lost chapters 1 and 4, Maudsley chapter 11).
    """
    by_no = {}
    for c in chapters:
        n = _chapter_no(c["title"])
        if n is not None:
            by_no.setdefault(n, c["start_page"])
    if len(by_no) < 3 or len(by_no) < 0.6 * len(chapters):
        return chapters
    lo, hi = min(by_no), max(by_no)
    pages = {c["start_page"] for c in chapters}
    added = []
    for c in removed:
        n = _chapter_no(c["title"])
        p = c["start_page"]
        if n is None or n in by_no or not (min(1, lo) <= n <= hi) or p in pages:
            continue
        before = max((pg for k, pg in by_no.items() if k < n), default=0)
        after = min((pg for k, pg in by_no.items() if k > n), default=10**9)
        if before < p < after:
            by_no[n] = p
            pages.add(p)
            added.append({"title": c["title"], "start_page": p})
    if not added:
        return chapters
    return sorted(chapters + added, key=lambda c: c["start_page"])


def _numbering_problem(chapters: list[dict]) -> str | None:
    """
    Why a bookmark chapter list can't be trusted, judged by the chapter
    numbers in its titles, or None. Catches outlines that skip chapters
    (only some chapters bookmarked), mix part numbers in with chapter numbers,
    or repeat chapters (end-of-book answer sections bookmarked as chapters).
    Lists with few numbered titles are not judged.
    """
    nums = []
    for ch in chapters:
        m = _LEAD_NO_RE.match(ch["title"])
        if m:
            nums.append(int(m.group(1)))
    if len(nums) < 3 or len(nums) < 0.6 * len(chapters):
        return None
    # One typo in a big book's outline (Goldman has "733" for 102) is forgiven; a mix-up is not.
    disorder = sum(1 for a, b in zip(nums, nums[1:]) if b <= a)
    if disorder > len(nums) // 50:
        return "chapter numbers out of order or repeated"
    present = set(nums)
    missing = sum(1 for n in range(nums[0], nums[-1] + 1) if n not in present)
    # Starting at chapter 2 or 3 means the first ones were missed; starting at 40 is a later volume.
    if 1 < nums[0] <= 10:
        missing += nums[0] - 1
    # One gap is forgiven (a chapter whose bookmark the check dropped, e.g. a short
    # intro); Oxford Handbook, missing 1, 2 and 5, is not.
    if missing > max(1, len(nums) // 20):
        return f"{missing} chapter numbers missing"
    return None
