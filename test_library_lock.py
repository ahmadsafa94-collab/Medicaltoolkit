"""
The specialty books need a plan, and the first screen (owner, 22 Dec 2026: "Make uploaded specialty books locked for guests
and free users. Users need to have a plan to use them. They can still upload their own books.").
  1. the rule: guest and free trial locked; Basic/Pro/Max accounts, a paid Telegram plan, the iMD days and the admin open;
     a trial that turns into a plan opens them;
  2. every endpoint that uses a specialty book answers 402 with limit "plan" when locked; the list and covers still show;
  3. the chat: a locked book isn't listed or usable, and its text says why;
  4. uploading one's own copy of a specialty book: refused as a duplicate only for someone who can open the library's;
  5. in the browser: a trial user's first screen (every card works), locked books and Ask; a plan user's Ask is ready.
Run: python test_library_lock.py  (prints "LIBRARY LOCK OK"). LOCK_SHOTS=dir saves screenshots.
"""
import asyncio
import os
import shutil

import test_web_start as ws  # its server and browser helpers (and the test environment)

import accounts
import library
import promos
import shared_library
import subscriptions
import webapp_api
from starlette.applications import Starlette
from starlette.testclient import TestClient

ADMIN = 999001
SHOTS = os.environ.get("LOCK_SHOTS")


def _library_book(title="Kaplan Sadock Synopsis of Psychiatry", specialty="Psychiatry"):
    os.makedirs(shared_library.BOOKS_DIR, exist_ok=True)
    path = os.path.join(shared_library.BOOKS_DIR, title.replace(" ", "_") + ".pdf")
    with open(path, "wb") as f:
        f.write(ws._pdf_bytes())
    bid = shared_library.add_book(specialty, title, path, 1, ADMIN)
    shared_library.set_chapters(bid, [{"title": "One", "start_page": 1, "end_page": 1}])
    shared_library.mark_indexed(bid, 3)
    return bid


def _client():
    app = Starlette(routes=webapp_api.routes, exception_handlers={webapp_api.HTTPException: webapp_api._api_error_handler})
    return TestClient(app, raise_server_exceptions=False)


def _account(name, tier):
    accounts.create_account(name, "Pw-12345", "", "", 30, tier)
    tok = accounts.web_login(name, "Pw-12345", "1.1.1.1")[0]
    return accounts.web_session(tok)["uid"], {"Authorization": f"Bearer {tok}"}


def check_rule():
    acc = subscriptions.library_access
    assert not acc(7001)                                            # a guest
    promos._mark_trial(7002, {})
    subscriptions.grant_premium(7002, 3, source="trial", tier="basic")
    assert subscriptions.is_premium(7002) and not acc(7002)         # the free trial: Basic, but no specialty books
    subscriptions.grant_premium(7002, 30, source="admin", tier="basic")
    assert acc(7002)                                                # it became a plan
    subscriptions.grant_premium(7003, 15, source="imd_gift", tier="basic")
    assert acc(7003) and acc(ADMIN)


def check_api(sh):
    c = _client()
    _, plan = _account("lock.basic", "basic")
    ended_uid, ended = _account("lock.ended", "pro")
    accounts._update("lock.ended", lambda a: a.__setitem__("expires_at", 1))
    calls = []   # every per-book GET/POST route of the app, so a new one can't be forgotten
    for r in webapp_api.routes:
        path = getattr(r, "path", "")
        if path.startswith("/api/books/{book_id}") and not path.endswith("/cover"):
            for m in sorted((r.methods or set()) - {"HEAD"}):
                calls.append((m, path.replace("{book_id}", sh)))
    assert len(calls) > 25, calls
    refused, other = [], []
    for m, path in calls * 2:
        if len(refused) + len(other) == len(calls):   # the second round: the same person on a free trial (past the guest checks)
            assert not [x for x in other if x[2] < 400 and "/jobs/" not in x[1]], other
            first_round = list(other)
            subscriptions.grant_premium(ended_uid, 3, source="trial", tier="basic")
            assert subscriptions.is_premium(ended_uid)
        path = path.replace("{job_type}", "summary").replace("{page}", "1").replace("{number}", "1")
        path = __import__("re").sub(r"\{[^}]+\}", "x1", path)
        r = c.request(m, path, headers=ended, **({"json": {}} if m != "GET" else {}))
        (refused if r.status_code == 402 and r.json().get("limit") == "plan" else other).append((m, path, r.status_code))
    # what isn't refused with "plan" must be another refusal, or a poll of one's own (empty) job: never the book
    leaks = [o for o in other if o[2] < 400 and "/jobs/" not in o[1]]
    if SHOTS:
        print("not refused with 'plan', trial:", other[len(first_round):])
    assert not leaks, leaks
    assert len(refused) > 10, (refused, other)
    r = c.post("/api/ask/multi", json={"book_ids": [sh], "question": "x?"}, headers=ended)
    assert r.status_code == 402 and r.json()["limit"] == "plan", r.text
    r = c.post(f"/api/shared/books/{sh}/library", json={"on": True}, headers=ended)
    assert r.status_code == 402 and library.library_shared_ids(ended_uid) == []
    assert c.post(f"/api/shared/books/{sh}/library", json={"on": False}, headers=ended).status_code == 200
    # seen, with covers, but marked locked
    lib = c.get("/api/ask/library", headers=ended).json()
    assert lib["library_access"] is False and any(b["book_id"] == sh for s in lib["specialties"] for b in s["books"])
    assert c.get("/api/me", headers=ended).json()["library_access"] is False
    assert c.get(f"/api/books/{sh}/cover", headers=ended).status_code == c.get(f"/api/shared/books/{sh}/cover", headers=ended).status_code != 402
    # a plan: open
    assert c.get("/api/me", headers=plan).json()["library_access"] is True
    assert c.get(f"/api/books/{sh}", headers=plan).status_code == 200
    assert c.get(f"/api/books/{sh}/file", headers=plan).status_code == 403    # for asking, never for reading
    assert c.post(f"/api/shared/books/{sh}/library", json={"on": True}, headers=plan).status_code == 200


def check_chat(sh):
    uid = 7010
    subscriptions.grant_premium(uid, 3, source="trial", tier="basic")
    library.upsert_shared_ref(uid, sh, shared_library.get_book(sh))
    own = library.add_book(uid, "Mine", "/x/mine.pdf", 3)
    assert set(library.list_books(uid)) == {sh, own} and set(library.usable_books(uid)) == {own}
    assert library.usable_book(uid, sh) is None and library.usable_book(uid, own)
    assert "plan" in library.unusable_text(uid, sh) and "available" in library.unusable_text(uid, "nope")
    subscriptions.grant_premium(uid, 30, source="admin", tier="basic")
    assert set(library.usable_books(uid)) == {sh, own} and library.usable_book(uid, sh)


def check_no_reading(sh):
    """The specialty books are for asking and studying: no plan opens their pages, only the admin (owner, 27 Dec 2026)."""
    c = _client()
    uid, plan = _account("lock.reader", "max")
    accounts.create_account("lock.admin", "Pw-12345", "", "", 30, "max")
    book = c.get(f"/api/books/{sh}", headers=plan).json()
    assert book["readable"] is False
    own = library.add_book(uid, "Mine", "/x/mine.pdf", 3)
    assert c.get(f"/api/books/{own}", headers=plan).json()["readable"] is True
    pages = [("GET", "file", None), ("POST", "bookmark", {"page": 2}), ("GET", "search?q=lithium", None),
             ("POST", "highlights", {"page": 1, "text": "x", "rects": [[0, 0, 1, 1]], "color": "yellow"}),
             ("POST", "explain", {"text": "some passage", "page": 1}), ("POST", "flashcards/from-selection", {"text": "some passage", "page": 1})]
    known = {getattr(r, "path", "").replace("/api/books/{book_id}/", "") for r in webapp_api.routes}
    for m, path, body in pages:
        assert path.split("?")[0] in known, (path, sorted(known))
        r = c.request(m, f"/api/books/{sh}/{path}", headers=plan, **({"json": body} if body else {}))
        assert r.status_code == 403 and "can't be opened to read" in r.text, (path, r.status_code, r.text)
    assert not webapp_api._may_read(uid, sh) and webapp_api._may_read(ADMIN, sh) and webapp_api._may_read(uid, own)
    # what an answer cites is still there: the passage's own words, a short piece of them
    assert library.today(uid)["last_book"] is None or library.today(uid)["last_book"]["book_id"] != sh


def _shot(page, name):
    if SHOTS:
        ws._wait_for(page, "!document.getElementById('splash')")
        page.wait_for_timeout(350)
        page.screenshot(path=os.path.join(SHOTS, name + ".png"))


def check_browser(sh, sh2):
    from playwright.sync_api import sync_playwright
    promos.WEB_TRIALS_PER_DAY = 5
    promos.WEB_TRIALS_PER_NETWORK = 1      # the second visitor is a guest without the trial
    ws.web_guest.IDS_PER_IP_PER_DAY = 10   # four visitors on one address
    server, url = ws._serve()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=ws._chromium())
            for size in ({"width": 390, "height": 844}, {"width": 1280, "height": 800}):
                ctx, page, errors = ws._new_page(browser)
                page.set_viewport_size(size)
                tag = "phone" if size["width"] < 500 else "desk"
                page.goto(url)
                if tag == "phone":     # the network's one free trial: the welcome, then the first screen
                    page.wait_for_selector(".app-dialog-msg", timeout=15000)
                    page.click(".app-dialog button[data-v='1']")
                # the app opens on Ask: the question box in the middle, and its "?" says how
                ws._wait_for(page, "!document.getElementById('splash') && !!askLib")
                assert ws._visible(page, "#view-ask") and page.evaluate("document.querySelector('#tabbar .tab').dataset.tab") == "view-ask"
                assert page.get_attribute("#ask-question", "placeholder") == "Ask your questions using AI"
                _shot(page, f"{tag}-0-home")
                page.click("#ask-help")
                assert "Choose the books" in page.inner_text("#ask-hint")
                box = page.evaluate("(() => { const r = document.getElementById('ask-hint').getBoundingClientRect(); return [r.top, r.left, innerWidth - r.right]; })()")
                assert min(box) >= 0, box
                _shot(page, f"{tag}-0-hint")
                page.click("#ask-hint-close")
                page.fill("#ask-question", "What is lithium for?")
                page.click("#ask-hint-close")                         # it opened by itself: no book chosen yet
                page.click("#ask-send")
                assert ws._visible(page, "#ask-hint") and page.input_value("#ask-question") == "What is lithium for?"
                page.click("#ask-hint [data-ask-from='mine']")
                assert ws._visible(page, "#ask-pane-mine") and not ws._visible(page, "#ask-pane-spec")
                # My books: Add books goes to the shelf, and Back returns to this list
                assert "My books" in page.inner_text("#ask-pick .subtab.is-active")
                _shot(page, f"{tag}-0-my-books")
                page.click("#ask-add-books")
                assert ws._visible(page, "#shelf-pane-mine") and ws._visible(page, "#btn-add-book") and ws._visible(page, "#view-shelf .app-back")
                _shot(page, f"{tag}-0-shelf-back")
                page.click("#view-shelf .app-back")
                assert ws._visible(page, "#ask-pane-mine") and ws._visible(page, "#ask-add-books")
                page.click("#ask-pick [data-asktab='spec']")
                assert not ws._visible(page, "#ask-add-books")
                page.click("#ask-pick [data-asktab='mine']")
                page.click("#ask-pick-done")
                page.fill("#ask-question", "")
                page.click("#tabbar [data-tab='view-shelf']")
                want = "upload" if tag == "phone" else "foryou"      # the shelf: one thing to do; the rest is in For you
                page.wait_for_selector(f"#shelf-empty [data-start='{want}']", timeout=15000)
                assert page.locator("#shelf-empty [data-start]").count() == 1
                ws._wait_for(page, "!document.getElementById('splash')")
                page.click("#btn-foryou" if tag == "phone" else "#shelf-empty [data-start='foryou']")
                keys = page.eval_on_selector_all(".foryou [data-start]", "els => els.map(e => e.dataset.start)")
                assert keys == (["upload", "ix", "drug", "calc", "spec"] if tag == "phone" else ["ix", "drug", "calc", "spec", "plans"]), keys
                ws._wait_for(page, "!document.getElementById('splash') || getComputedStyle(document.getElementById('splash')).visibility === 'hidden'")
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
                _shot(page, f"{tag}-1-start")
                # a locked specialty: books seen, a tap shows the plans
                page.click(".foryou [data-start='spec']")
                ws._wait_for(page, "!!document.querySelector('#shelf-spec-grid .is-locked .lock-badge')")
                assert ws._visible(page, "#shelf-spec-lock")
                assert page.query_selector("#shelf-spec-grid .lib-toggle") is None
                _shot(page, f"{tag}-2-specialty")
                page.click("#shelf-spec-grid .book-tile")
                ws._wait_for(page, "!document.getElementById('plans-sheet').hidden")
                assert "specialty books come with a plan" in page.inner_text("#plans-reason")
                assert "All the specialty books" in page.inner_text("#plans-sheet")
                page.click("#plans-close")
                # Ask: nothing to ask yet, so what can be done
                page.click("#tabbar [data-tab='view-ask']")
                ws._wait_for(page, "!!document.querySelector('#ask-start [data-ask-go]') && !document.getElementById('ask-start').hidden")
                _shot(page, f"{tag}-3-ask")
                page.click(".ask-from [data-ask-from='spec']")
                ws._wait_for(page, "!!document.querySelector('#ask-shared-books .is-locked')")
                assert page.query_selector("#ask-shared-books input[type=checkbox]") is None and not ws._visible(page, "#ask-tick-all")
                _shot(page, f"{tag}-4-picker")
                page.click("#ask-shared-books [data-library-plans]")
                ws._wait_for(page, "!document.getElementById('plans-sheet').hidden")
                page.click("#plans-close")
                page.click("#ask-pick-done")
                # the calculator card
                page.click("#tabbar [data-tab='view-shelf']")
                page.click("#view-shelf [data-shelftab='mine']")
                page.click("#btn-foryou")
                page.click(".foryou [data-start='calc']")
                ws._wait_for(page, "!document.getElementById('view-calc').hidden && !!document.querySelector('.calc-row')")
                # the two example drugs, added and ready to check (nothing spent yet)
                page.route("**/api/drugs/resolve", lambda r: r.fulfill(json={"name": r.request.post_data_json["name"]}))
                page.click("#tabbar [data-tab='view-shelf']")
                page.click("#btn-foryou")
                page.click(".foryou [data-start='ix']")
                ws._wait_for(page, "document.querySelectorAll('#interaction-chips .chip').length === 2 && !document.getElementById('interaction-check').disabled")
                page.click("#tabbar [data-tab='view-shelf']")
                page.click("#btn-foryou")
                page.click(".foryou [data-start='drug']")
                ws._wait_for(page, "document.getElementById('lookup-drug-input').value === 'Metformin'")
                assert not errors, errors
                ctx.close()

            # A plan: Pro has the whole specialty chosen, Basic one book; the first time, the specialty is asked.
            for tier, n in (("pro", 2), ("basic", 1)):
                accounts.create_account(f"ui.{tier}", "Pw-12345", "", "", 30, tier)
                ctx, page, errors = ws._new_page(browser)
                page.set_viewport_size({"width": 390, "height": 844})
                page.goto(url)
                page.wait_for_selector("#shelf-empty [data-start]", state="attached", timeout=15000)
                page.evaluate("openLoginSheet()")
                ws._wait_for(page, "document.activeElement && document.activeElement.id === 'login-user'")   # its delayed focus
                page.fill("#login-user", f"ui.{tier}")
                page.fill("#login-pass", "Pw-12345")
                page.click("#login-go")
                page.wait_for_timeout(300)
                assert not (ws._visible(page, "#login-error")), page.inner_text("#login-error")
                ws._wait_for(page, "typeof me !== 'undefined' && me && me.library_access === true")
                ws._wait_for(page, "!!document.querySelector(\"#shelf-empty [data-start='upload']\") && !document.getElementById('splash')")
                page.evaluate("openForYou()")
                ws._wait_for(page, "!!document.querySelector(\".foryou [data-start='spec'] use[href='#i-hospital']\")")
                page.click(".foryou-close")
                _shot(page, f"{tier}-1-start")
                page.click("#tabbar [data-tab='view-ask']")
                try:
                    page.wait_for_selector("#ask-start [data-ask-specialty='Psychiatry']", timeout=8000)
                except Exception:
                    raise AssertionError(page.evaluate("JSON.stringify([me, askSelected.size, askLib && askLib.library_access, document.getElementById('ask-start').outerHTML, document.querySelector('section.view:not([hidden])').id])") + str(errors))
                _shot(page, f"{tier}-2-ask-specialty")
                page.click("#ask-start [data-ask-specialty='Psychiatry']")
                page.wait_for_selector("#ask-start [data-ask-example]")
                assert page.evaluate("askSelected.size") == n, page.evaluate("askSelected.size")
                assert page.inner_text(".ask-from [data-ask-from='spec'] .pick-n") == str(n) and page.locator("#ask-res-list .res-chip").count() == n
                # a citation of a specialty book: its passage on a card, the book stays closed
                page.evaluate(f"openSource('{sh}', 7, 'Lithium is first line.', 1, 'Kaplan')")
                page.wait_for_selector(".citation blockquote")
                assert "Lithium is first line." in page.inner_text(".citation") and "page 7" in page.inner_text(".citation")
                _shot(page, f"{tier}-2b-citation")
                page.click(".citation [data-foryou-close]")
                page.evaluate(f"openBook('{sh}')")
                ws._wait_for(page, "!document.getElementById('view-book').hidden && !document.getElementById('book-noread').hidden")
                assert not ws._visible(page, ".action-btn[data-action='read']")
                page.evaluate("openReader(1)")
                assert not ws._visible(page, "#view-reader")
                _shot(page, f"{tier}-2c-book")
                page.evaluate("showView('view-ask')")
                page.click("#ask-start [data-ask-example]")
                assert page.input_value("#ask-question") and not page.is_disabled("#ask-send")
                _shot(page, f"{tier}-3-ask-ready")
                page.reload()                                          # next visit: already chosen
                ws._wait_for(page, "typeof me !== 'undefined' && me && me.specialty === 'Psychiatry'")
                page.click("#tabbar [data-tab='view-ask']")
                ws._wait_for(page, f"askSelected.size === {n}")
                page.click(".ask-from [data-ask-from='spec']")
                page.click("#ask-clear")                               # cleared stays cleared
                page.click("#ask-pick-done")
                page.click("#tabbar [data-tab='view-drugs']")
                page.click("#tabbar [data-tab='view-ask']")
                page.wait_for_timeout(500)
                assert page.evaluate("askSelected.size") == 0
                assert not errors, errors
                ctx.close()
            browser.close()
    finally:
        server.should_exit = True


def test_library_lock():
    try:
        sh = _library_book()
        sh2 = _library_book("Stahl Essential Psychopharmacology Neuroscience")
        check_rule()
        check_api(sh)
        check_chat(sh)
        check_no_reading(sh)
        check_browser(sh, sh2)
    finally:
        shutil.rmtree(ws._tmp, ignore_errors=True)


if __name__ == "__main__":
    test_library_lock()
    print("LIBRARY LOCK OK")
