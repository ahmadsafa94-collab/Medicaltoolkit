"""
Cancelling work midway, the book page's "In progress" list, and the whole-book summary limit (owner, 31 Dec 2026: "add a
cancel button when a specific operation is pending", "show what's pending on this page", "a limit of 200 pages").
  1. a whole-book summary of a book over 200 pages is refused before any AI call; at 200 pages it runs;
  2. a summary cancelled midway stops: no AI call after the one under way, its place among the running actions is freed,
     and the same summary started again at once isn't disturbed by the cancelled one;
  3. a quiz, flashcards and a case cancelled during their only AI call leave nothing behind;
  4. chapter division and preparing one's own book go back to what they were; a specialty book's index can't be cancelled;
  5. chapter files: the rest isn't sent; another user's job, or a finished one, can't be cancelled;
  6. in the browser: Cancel under the summary, the In progress list (open, cancel), and no whole-book button on a long book.
Run: python test_cancel_jobs.py  (prints "CANCEL JOBS OK"). CANCEL_SHOTS=dir saves screenshots.
"""
import io
import json
import os
import shutil
import threading
import time
from types import SimpleNamespace as NS

import test_web_start as ws  # its server and browser helpers (and the test environment)

import httpx

import accounts
import case_practice
import chapter_ai
import flashcards
import library
import pdf_processor
import pdf_qa
import shared_library
import subscriptions
import webapp_api

SHOTS = os.environ.get("CANCEL_SHOTS")


class FakeAI:
    """Every Claude call waits at the gate, so a test can cancel during it."""
    def __init__(self):
        self.calls = 0
        self.gate = threading.Event()
        self.text = "Key points of this part."

    def create(self, **kw):
        self.calls += 1
        self.gate.wait(20)
        return NS(content=[NS(type="text", text=self.text)], usage=NS(input_tokens=1000, output_tokens=100),
                  stop_reason="end_turn", model=kw["model"])


ai = FakeAI()


def _pdf(pages):
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    for i in range(pages):
        c.drawString(72, 720, f"Page {i + 1}. Lithium is a mood stabiliser with a narrow therapeutic range.")
        c.showPage()
    c.save()
    return buf.getvalue()


CHAPTERS = [{"title": f"Chapter {i + 1}", "start_page": i + 1, "end_page": i + 1} for i in range(6)]


def _library_book(title, page_count):
    os.makedirs(shared_library.BOOKS_DIR, exist_ok=True)
    path = os.path.join(shared_library.BOOKS_DIR, title.replace(" ", "_") + ".pdf")
    with open(path, "wb") as f:
        f.write(_pdf(6))
    bid = shared_library.add_book("Psychiatry", title, path, page_count, 999001)
    shared_library.set_chapters(bid, CHAPTERS)
    shared_library.mark_indexed(bid, 3)
    return bid


def _own_book(uid, title, pages=6):
    path = os.path.join(ws._tmp, f"own-{title}.pdf")
    with open(path, "wb") as f:
        f.write(_pdf(pages))
    return library.add_book(uid, title, path, 6)


class User:
    def __init__(self, url, name, tier="pro"):
        accounts.create_account(name, "Pw-12345", "", "", 30, tier)
        self.token = accounts.web_login(name, "Pw-12345", "1.1.1.1")[0]
        self.uid = accounts.web_session(self.token)["uid"]
        self.http = httpx.Client(base_url=url.split("/webapp/")[0], headers={"Authorization": f"Bearer {self.token}"}, trust_env=False)

    def post(self, path, body=None):
        return self.http.post(path, json=body or {})

    def job(self, bid, kind):
        return self.http.get(f"/api/books/{bid}/jobs/{kind}").json()

    def cancel(self, bid, kind):
        r = self.post(f"/api/books/{bid}/jobs/{kind}/cancel")
        assert r.status_code == 200, r.text
        return r.json()

    def jobs(self, bid=None):
        return self.http.get("/api/jobs" + (f"?book_id={bid}" if bid else "")).json()["jobs"]


def _until(fn, what, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return
        time.sleep(0.03)
    raise AssertionError("timed out: " + what)


def _closed():
    ai.gate, ai.calls = threading.Event(), 0


def _idle(u):
    _until(lambda: not subscriptions._running.get(u.uid), "the running place is freed")


def check_summary(u, short, long):
    _closed()
    r = u.post(f"/api/books/{long}/summarize", {"scope": "book"})
    assert r.status_code == 400 and "up to 200 pages" in r.json()["detail"] and "5496" in r.json()["detail"], r.text
    assert ai.calls == 0 and not u.jobs()

    assert u.post(f"/api/books/{short}/summarize", {"scope": "book"}).json()["started"]
    _until(lambda: ai.calls == 1, "the first AI call")
    row = u.jobs(short)
    assert [(j["type"], j["status"], j["can_cancel"]) for j in row] == [("summary:book", "running", True)], row
    old_gate = ai.gate
    assert u.cancel(short, "summary:book") == {"cancelled": True, "status": "cancelled"}
    assert u.job(short, "summary:book")["status"] == "cancelled" and u.jobs() == []
    assert subscriptions._running.get(u.uid) == 1          # its last step still counts as running
    # the same one again at once, while the cancelled one is still on its last step
    ai.gate = threading.Event()
    assert u.post(f"/api/books/{short}/summarize", {"scope": "book"}).json()["started"]
    _until(lambda: ai.calls == 2, "the new run's first call")
    old_gate.set()
    _until(lambda: subscriptions._running.get(u.uid) == 1, "the cancelled run ended")
    time.sleep(0.3)
    assert ai.calls == 2, ai.calls                          # not one call more from the cancelled run
    job = u.job(short, "summary:book")
    assert job["status"] == "running" and not job["progress"], job
    ai.gate.set()
    _until(lambda: u.job(short, "summary:book")["status"] == "done", "the new run finishes")
    assert ai.calls == 1 + 6 + 1, ai.calls                  # six chapters and the overview
    assert u.cancel(short, "summary:book") == {"cancelled": False, "status": "done"}
    assert u.job(short, "summary:book")["result"]
    _idle(u)


def check_one_call(u, other, bid):
    # flashcards
    _closed()
    ai.text = json.dumps([{"front": f"Q{i}", "back": "A"} for i in range(5)])
    assert u.post(f"/api/books/{bid}/flashcards/generate", {"chapter_indices": [0], "num_cards": 5}).json()["started"]
    _until(lambda: ai.calls == 1, "flashcards call")
    assert other.cancel(bid, "flashcards")["cancelled"] is False    # someone else's
    assert u.job(bid, "flashcards")["status"] == "running"
    assert u.cancel(bid, "flashcards")["cancelled"]
    ai.gate.set()
    _idle(u)
    assert u.job(bid, "flashcards")["status"] == "cancelled" and not flashcards.cards_for_chapters(u.uid, bid, [0])
    # quiz
    _closed()
    ai.text = json.dumps([{"question": "Q", "options": ["a", "b", "c", "d"], "correct_index": 0, "explanation": "e"}])
    assert u.post(f"/api/books/{bid}/quiz", {"chapter_indices": [0], "difficulty": "easy", "num_questions": 1}).json()["started"]
    _until(lambda: ai.calls == 1, "quiz call")
    assert u.cancel(bid, "quiz")["cancelled"]
    ai.gate.set()
    _idle(u)
    assert u.job(bid, "quiz")["status"] == "cancelled"
    # case: not started for the user, and today's allowance given back
    _closed()
    ai.text = json.dumps({"patient": {"name": "Sam", "age": "54 years", "sex": "male"}, "setting": "Clinic", "opening": "I feel low.",
                          "history": "Two weeks.", "vitals": "Normal", "examination": "Normal", "investigations": [],
                          "diagnosis": "Depression", "differentials": ["x"], "management": "y", "key_questions": ["z"], "teaching_points": ["t"]})
    level = next(iter(case_practice.LEVELS))
    before = subscriptions.usage_summary(u.uid)["usage"].get("cases", 0)
    r = u.post(f"/api/books/{bid}/case", {"chapter_index": 1, "level": level})
    assert r.json().get("started"), r.text
    _until(lambda: ai.calls == 1, "case call")
    assert u.cancel(bid, "case")["cancelled"]
    ai.gate.set()
    _idle(u)
    assert not case_practice.list_cases(u.uid, bid) and subscriptions.usage_summary(u.uid)["usage"].get("cases", 0) == before
    ai.text = "Key points of this part."


def check_own_book(u, shared_bid):
    bid = _own_book(u.uid, "Notes")
    status = lambda: library.get_book(u.uid, bid)["chapters_status"]
    # chapters (the second time another file: the first one's chapters are remembered by content, so no AI is asked)
    ai_chapters = json.dumps([{"title": "One", "start_page": 1}, {"title": "Two", "start_page": 4}])
    for want, had in (("none", None), ("done", CHAPTERS)):
        if had:
            bid = _own_book(u.uid, "Notes two", 7)
            library.set_chapters(u.uid, bid, had)
        _closed()
        ai.text = ai_chapters
        assert u.post(f"/api/books/{bid}/chapters").json()["started"]
        _until(lambda: ai.calls == 1, "chapter call")
        assert status() == "pending"
        assert u.cancel(bid, "chapters")["cancelled"] and status() == want
        ai.gate.set()
        _idle(u)
        assert status() == want and (library.get_book(u.uid, bid).get("chapters") or None) == had
    ai.text = "Key points of this part."

    # preparing it for questions: three batches, cancelled during the first
    gate, batches = threading.Event(), []

    def embed(inputs, model, input_type):
        batches.append(1)
        gate.wait(20)
        return NS(results=[NS(embeddings=[[0.1] * 4 for _ in w]) for w in inputs], total_tokens=10)
    old = pdf_qa.voyage_client.contextualized_embed, pdf_qa._CONTEXT_REQUEST_CHARS, pdf_qa._CONTEXT_WINDOW_CHARS
    pdf_qa.voyage_client.contextualized_embed, pdf_qa._CONTEXT_REQUEST_CHARS, pdf_qa._CONTEXT_WINDOW_CHARS = embed, 100, 100
    try:
        assert u.post(f"/api/books/{bid}/index").json()["started"]
        _until(lambda: batches, "the first batch")
        assert [(j["type"], j["can_cancel"]) for j in u.jobs(bid)] == [("index", True)]
        assert "index" not in [j["type"] for j in u.jobs()]     # only on the book's own page
        assert u.cancel(bid, "index")["cancelled"]
        gate.set()
        _idle(u)
        assert len(batches) == 1 and not library.get_book(u.uid, bid).get("qa_indexed") and u.jobs(bid) == []
    finally:
        pdf_qa.voyage_client.contextualized_embed, pdf_qa._CONTEXT_REQUEST_CHARS, pdf_qa._CONTEXT_WINDOW_CHARS = old
    shared_job = {"status": "running", "user_id": u.uid, "book_id": shared_bid, "type": "index"}
    assert not webapp_api._cancellable(shared_job, u.uid)     # a specialty book's: everyone's

    # chapter files
    sent, gate2 = [], threading.Event()

    class Bot:
        async def send_document(self, **kw):
            sent.append(kw["caption"])
            while not gate2.is_set():
                await webapp_api.asyncio.sleep(0.02)

    async def no_kb(*a):
        return None
    keep = webapp_api.tg_bot, webapp_api._chat_id, webapp_api.build_chapter_ai_kb
    webapp_api.tg_bot, webapp_api._chat_id, webapp_api.build_chapter_ai_kb = Bot(), lambda user: 1, no_kb
    try:
        assert u.post(f"/api/books/{bid}/chapters/send").json()["started"]
        _until(lambda: sent, "the first file")
        assert u.cancel(bid, "send_chapters")["cancelled"]
        r = u.post(f"/api/books/{bid}/chapters/send")
        assert r.status_code == 429 and "still stopping" in r.text, r.text
        gate2.set()
        _until(lambda: not webapp_api._stopping, "sending stopped")
        assert len(sent) == 1, sent
        assert u.post(f"/api/books/{bid}/chapters/send").json()["started"]
        _until(lambda: u.job(bid, "send_chapters")["status"] == "done", "sent again")
        assert len(sent) == 1 + 6, sent
    finally:
        webapp_api.tg_bot, webapp_api._chat_id, webapp_api.build_chapter_ai_kb = keep
    assert not webapp_api._cancel_flags and not webapp_api._stopping, (webapp_api._cancel_flags, webapp_api._stopping)


def check_browser(url, u, short, long):
    from playwright.sync_api import sync_playwright
    _closed()

    def shot(page, name):
        if SHOTS:
            page.wait_for_timeout(350)
            page.screenshot(path=os.path.join(SHOTS, name + ".png"))

    def ok(page):
        page.click(".app-dialog button[data-v='1']")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=ws._chromium())
        for theme in ("light", "dark"):
            _closed()
            webapp_api._jobs.clear()
            ctx = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, color_scheme=theme)
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.route("https://telegram.org/**", lambda r: r.fulfill(status=200, content_type="application/javascript", body=ws.TG_STUB))
            page.add_init_script(f"localStorage.setItem('mtk_web_token', {json.dumps(u.token)})")
            page.goto(url)
            ws._wait_for(page, "typeof me !== 'undefined' && !!me && !document.getElementById('splash')")
            if theme == "dark":
                page.evaluate("document.documentElement.dataset.theme = 'midnight'")
            page.evaluate(f"openBook('{long}')")
            ws._wait_for(page, "!document.getElementById('view-book').hidden")
            assert not ws._visible(page, "#book-jobs")
            page.click(".action-btn[data-action='summarize']")
            assert page.query_selector("#summarize-book") is None and "up to 200 pages" in page.inner_text("#summarize-book-limit")
            # a chapter: Cancel under it, the first time kept going ("Cancel" in the question), then really cancelled
            page.select_option("#summarize-chapter-select", "2")
            page.click("#summarize-chapter")
            page.wait_for_selector("#summarize-result .job-cancel")
            shot(page, f"{theme}-1-summary")
            page.click("#summarize-result .job-cancel")
            page.click(".app-dialog button[data-v='0']")
            assert u.job(long, "summary:chapter:2")["status"] == "running"
            page.click("#summarize-result .job-cancel")
            shot(page, f"{theme}-2-confirm")
            ok(page)
            ws._wait_for(page, "document.getElementById('summarize-result').textContent.trim() === 'Cancelled.'")
            assert u.job(long, "summary:chapter:2")["status"] == "cancelled"
            ai.gate.set()
            _idle(u)
            _closed()
            # two at once, then Back: both listed on the book's page
            page.select_option("#summarize-chapter-select", "3")
            page.click("#summarize-chapter")
            page.wait_for_selector("#summarize-result .job-cancel")
            page.evaluate("closeBookTool()")
            page.click(".action-btn[data-action='flashcards']")
            page.wait_for_selector("#book-panel button")
            u.post(f"/api/books/{long}/flashcards/generate", {"chapter_indices": [0], "num_cards": 5})
            page.evaluate("closeBookTool()")
            ws._wait_for(page, "document.querySelectorAll('#book-jobs .book-job').length === 2")
            text = page.inner_text("#book-jobs")
            assert "In progress" in text and "Summary: Chapter 4" in text and "Flashcards" in text, text
            shot(page, f"{theme}-3-in-progress")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.click("#book-jobs .book-job:has-text('Summary') .book-job-open")
            page.wait_for_selector("#summarize-result .job-cancel")
            assert "Summarize" in page.inner_text("#book-tool") and not ws._visible(page, "#book-jobs")
            page.evaluate("closeBookTool()")
            ws._wait_for(page, "document.querySelectorAll('#book-jobs .book-job').length === 2")
            page.click("#book-jobs .book-job:has-text('Flashcards') [data-job-cancel]")
            ok(page)
            ws._wait_for(page, "document.querySelectorAll('#book-jobs .book-job').length === 1")
            assert u.job(long, "flashcards")["status"] == "cancelled"
            # the other one finishes: the list goes, the banner says it's ready
            ai.gate.set()
            ws._wait_for(page, "document.getElementById('book-jobs').hidden && !!document.getElementById('job-banner') && !document.getElementById('job-banner').hidden")
            assert "Chapter summary is ready" in page.inner_text("#job-banner")
            page.click("#job-banner-open")
            ws._wait_for(page, "document.getElementById('summarize-result').textContent.includes('Key points of this part.')")
            # a short book still has the whole-book button
            page.evaluate(f"openBook('{short}')")
            ws._wait_for(page, f"currentBook.book_id === '{short}' && !document.getElementById('view-book').classList.contains('tool-open')")
            page.click(".action-btn[data-action='summarize']")
            assert ws._visible(page, "#summarize-book")
            assert not errors, errors
            ctx.close()
            _idle(u)
            shutil.rmtree(webapp_api.ai_reuse._DIR, ignore_errors=True)   # so the next round asks the AI again
        browser.close()


def test_cancel_jobs():
    pdf_processor.client.messages.create = ai.create
    assert chapter_ai.client is pdf_processor.client and case_practice.client is pdf_processor.client
    server, url = ws._serve()
    try:
        short, long = _library_book("Short Handbook of Psychiatry", 200), _library_book("Tasman Psychiatry", 5496)
        u, other = User(url, "cancel.one"), User(url, "cancel.two")
        check_summary(u, short, long)
        check_one_call(u, other, short)
        check_own_book(u, short)
        check_browser(url, u, short, long)
    finally:
        ai.gate.set()
        server.should_exit = True
        shutil.rmtree(ws._tmp, ignore_errors=True)


if __name__ == "__main__":
    test_cancel_jobs()
    print("CANCEL JOBS OK")
