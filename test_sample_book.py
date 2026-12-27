"""
The sample book (sample_book.py; owner, 25 Dec 2026): one ready book the free trial may open.
  1. it joins the library once, with its chapters, and isn't added again after an admin removes it;
  2. the free trial opens it (read, ask, chapters, a case, the chat); every other specialty book stays locked for the
     trial; a guest without the trial gets neither; a plan opens both;
  3. in the browser: the welcome's first button leads to Ask with the book chosen and its example questions.
Run: python test_sample_book.py  (prints "SAMPLE BOOK OK"). SHOTS=dir saves screenshots.
"""
import asyncio
import os

import test_web_start as ws
import test_library_lock as lock

import accounts
import book_qa_flow
import case_practice
import library
import pdf_qa
import promos
import sample_book
import shared_library
import subscriptions
import web_guest
import webapp_api

SHOTS = os.environ.get("SHOTS")
SID = sample_book.BOOK_ID
G = {"X-Web-Guest": "1"}


def check_added():
    import pypdf
    pages = pypdf.PdfReader(sample_book.FILE).pages
    assert len(pages) == sample_book.PAGES and shared_library.is_shared_id(SID)
    assert sample_book.ensure() is True and sample_book.ensure() is False
    b = shared_library.get_book(SID)
    assert os.path.getsize(b["pdf_path"]) == os.path.getsize(sample_book.FILE)
    ch = b["chapters"]
    assert len(ch) == len(sample_book._STARTS) and ch[0]["start_page"] == 2 and ch[-1]["end_page"] == sample_book.PAGES
    for a, z in zip(ch, ch[1:]):
        assert a["end_page"] + 1 == z["start_page"], (a, z)
    for c in ch:              # each chapter's page carries its title (or the one-line page before it)
        text = "".join("".join((pages[c["start_page"] - 1 + n].extract_text() or "").split()) for n in (0, 1)).lower()
        assert "".join(c["title"].split(":")[0].split()).lower() in text, c
    cover = " ".join((pages[0].extract_text() or "").split())      # what CC BY 4.0 asks for
    assert "Creative Commons Attribution 4.0" in cover and "What was changed" in cover
    assert "CC BY 4.0" in sample_book.SOURCE and "Excerpt" in sample_book.SOURCE
    # removed by the admin: stays away, and nothing is offered any more
    assert not sample_book.ready()
    shared_library.mark_indexed(SID, 9)
    assert sample_book.ready()
    shared_library.remove_book(SID)
    assert sample_book.ensure() is False and not sample_book.ready() and shared_library.get_book(SID) is None
    data = shared_library._load(); data["seeded"] = []; shared_library._save(data)
    # the app's start adds it and indexes it by itself
    started = []
    real = webapp_api._start_shared_index
    webapp_api._start_shared_index = lambda bid: started.append(bid) or True
    try:
        asyncio.run(webapp_api.backfill_shared_chapters())
    finally:
        webapp_api._start_shared_index = real
    assert SID in started


def check_access(other):
    c = lock._client()
    trial, guest = web_guest.new_guest("203.0.113.5"), web_guest.new_guest("203.0.113.6")
    subscriptions.grant_promo(trial, 3, "trial", 50)
    promos._mark_trial(trial, {"started_at": 1}); promos._mark_trial(guest, {"refused": "x"})
    ck = {u: {"Cookie": f"{web_guest.COOKIE_NAME}={web_guest.make_cookie(u)}", **G} for u in (trial, guest)}
    t, g = ck[trial], ck[guest]
    _, plan = lock._account("sample.basic", "basic")
    assert c.get("/api/me", headers=t).json()["sample_book"] is None         # not searchable yet: not offered
    assert "The specialty books come" in promos.trial_start_text(1, web=True)
    shared_library.mark_indexed(SID, 9)
    m = c.get("/api/me", headers=t).json()
    assert m["library_access"] is False and m["sample_book"]["book_id"] == SID and len(m["sample_book"]["examples"]) == 3
    assert "WisTech Open" in m["sample_book"]["source"]
    for text in (promos.trial_start_text(1, web=True), promos.trial_start_text(1)):
        assert "sample book" in text and "other specialty books come with a plan" in text
    assert c.get("/api/me", headers=g).json()["sample_book"] is None and c.get("/api/me", headers=plan).json()["sample_book"] is None
    for h, sample_ok, other_ok in ((t, True, False), (g, False, False), (plan, True, True)):
        for bid, ok in ((SID, sample_ok), (other, other_ok)):
            for path in ("", "/file", "/notes"):
                r = c.get(f"/api/books/{bid}{path}", headers=h)
                if path == "/file":      # never opened to read, whoever asks
                    assert r.status_code == 403, (bid, r.status_code)
                    continue
                assert (r.status_code in (200, 206)) if ok else (r.status_code == 402 and r.json()["limit"] == "plan"), (bid, path, r.status_code)
            assert (c.post(f"/api/shared/books/{bid}/library", json={"on": True}, headers=h).status_code == 200) is ok
    # asking: the sample alone passes the lock; with another specialty book, or for a guest, the whole question is refused
    asked = []

    async def answer(*a, **k):
        asked.append(a); raise pdf_qa.IndexingError("stop here")
    for name in [n for n in dir(pdf_qa) if n.startswith("answer_question")]:
        setattr(pdf_qa, name, answer)
    ask = lambda ids, h: c.post("/api/ask/multi", json={"book_ids": ids, "question": "PID?"}, headers=h)
    assert ask([SID], t).status_code != 402 and asked
    for ids, h in (([SID, other], t), ([other], t), ([SID], g)):
        r = ask(ids, h); assert r.status_code == 402 and r.json()["limit"] == "plan", (ids, r.text)
    # a practice case on either book
    real = case_practice.load
    for bid, h, ok in ((SID, trial, True), (other, trial, False), (SID, guest, False)):
        case_practice.load = lambda u, i, b=bid: {"book_id": b, "created_at": __import__("time").time()}
        try:
            asyncio.run(webapp_api._case_call(h, "x", lambda u: "ok")); got = True
        except webapp_api.ApiError as e:
            got = False; assert e.status_code == 402
        assert got is ok, (bid, h)
    case_practice.load = real
    # the chat's list: the sample for a Telegram person on the trial, nothing locked
    said = []

    async def say(text, reply_markup=None): said.append((text, str(reply_markup)))
    subscriptions.grant_promo(7301, 3, "trial", 50)
    asyncio.run(book_qa_flow.show_book_picker(say, 7301))
    asyncio.run(book_qa_flow.show_book_picker(say, 7302))
    assert SID in said[0][1] and other not in said[0][1] and SID not in said[1][1]
    assert set(library.usable_books(7301)) == {SID}
    subscriptions.end_trial(trial)
    assert c.get(f"/api/books/{SID}", headers=t).status_code == 402          # the trial is over: locked again
    assert c.get("/api/me", headers=t).json()["sample_book"] is None


def check_browser(browser, url):
    for tag, size in (("phone", {"width": 390, "height": 780}), ("desk", {"width": 1280, "height": 800})):
        ctx, page, errors = ws._new_page(browser)
        page.set_viewport_size(size)
        page.goto(url)
        page.wait_for_selector(".trial-welcome", timeout=15000)
        ws._wait_for(page, "!document.getElementById('splash')")
        keys = page.eval_on_selector_all(".trial-welcome [data-start]", "b => b.map(x => x.dataset.start)")
        assert keys == ["sample", "upload", "ix", "calc"], keys
        assert page.locator(".trial-welcome .is-main").count() == 1
        assert page.evaluate("document.querySelector('.trial-welcome').getBoundingClientRect().bottom <= innerHeight")
        if SHOTS: page.wait_for_timeout(400); page.screenshot(path=f"{SHOTS}/{tag}-1-welcome.png")
        page.click(".trial-welcome [data-start=sample]")
        page.wait_for_selector("#ask-start [data-ask-example]", timeout=10000)
        assert page.locator("#ask-start [data-ask-example]").count() == 3
        assert "Health Alterations" in page.inner_text("#ask-res-list") and "CC BY 4.0" in page.inner_text("#ask-start")
        page.locator("#ask-start [data-ask-example]").first.click()
        assert "stable angina" in page.input_value("#ask-question") and page.is_enabled("#ask-send")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        if SHOTS: page.screenshot(path=f"{SHOTS}/{tag}-2-ask.png")
        # choosing: this one can be ticked, the others are locked
        page.click(".ask-from [data-ask-from='spec']")
        ws._wait_for(page, f"!!document.querySelector('#ask-shared-books input[data-id=\"{SID}\"]:checked')")
        page.fill("#ask-search", "psychiatry") if page.query_selector("#ask-search") else page.select_option("#ask-specialty", "Psychiatry")
        ws._wait_for(page, "!!document.querySelector('#ask-shared-books .is-locked')")
        page.click("#ask-pick-done")
        # the empty shelf offers it beside uploading, and its page has the study tools but no reading
        page.click("#tabbar [data-tab='view-shelf']")
        ws._wait_for(page, "!!document.querySelector(\"#shelf-empty [data-start='sample']\") && !!document.querySelector(\"#shelf-empty [data-start='upload']\")")
        if SHOTS: page.screenshot(path=f"{SHOTS}/{tag}-3-shelf.png")
        page.evaluate(f"openBook('{SID}')")
        ws._wait_for(page, "document.getElementById('plans-sheet').hidden && document.getElementById('view-shelf').hidden")
        assert not ws._visible(page, ".action-btn[data-action='read']")
        assert not errors, errors
        ctx.close()


def test_sample_book():
    other = lock._library_book()
    check_added()
    check_access(other)
    if not ws._chromium():
        print("no Chromium: the browser part is skipped"); return
    from playwright.sync_api import sync_playwright
    server, url = ws._serve()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=ws._chromium())
            try:
                check_browser(browser, url)
            finally:
                browser.close()
    finally:
        server.should_exit = True


if __name__ == "__main__":
    test_sample_book()
    print("SAMPLE BOOK OK")
