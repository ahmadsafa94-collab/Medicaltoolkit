"""
Owner, 24 Dec 2026: what costs nothing is free for everyone (interaction checks, patient lists, drug look-up,
calculators), the AI keeps its limits; the trial's welcome has big buttons; a window that is open keeps the page behind it
still; exports, highlights, notes and bookmarks need no plan; a wrong address gets a page, the app's own calls keep JSON; the website can be zoomed.
Run: python test_free_tools.py  (prints "FREE TOOLS OK"), or with pytest.
"""
import os

import test_web_start as tws  # noqa: E402  (sets the test storage)
import subscriptions
import web_guest
import webapp_api
from starlette.testclient import TestClient

GUEST = {"X-Web-Guest": "1", "X-Real-IP": "203.0.113.77"}


def _api():
    c = TestClient(webapp_api.app, base_url="https://testserver", raise_server_exceptions=False, headers=GUEST)
    gid = web_guest.new_guest("203.0.113.77")
    c.cookies.set(web_guest.COOKIE_NAME, web_guest.make_cookie(gid))
    assert subscriptions.tier_of(gid) is None
    # interaction checks: far past the old 3 a week, and past 3 people's worth from one network
    for i in range(14):
        r = c.post("/api/drugs/interactions", json={"names": ["Warfarin", "Ibuprofen"]})
        assert r.status_code == 200, (i, r.status_code, r.text[:200])
    assert r.json()["result"]["interactions"], r.text[:200]
    # patient lists: more than the old 3
    for i in range(5):
        r = c.post("/api/patients", json={"label": f"P{i}", "drugs": [{"name": "Warfarin"}, {"name": "Ibuprofen"}]})
        assert r.status_code == 200, (i, r.text[:200])
    lst = c.get("/api/patients").json()
    assert len(lst["patients"]) == 5 and lst["can_add"] and lst["limit"] == 200, lst
    assert c.get("/api/calculators").status_code == 200
    # the AI keeps its limits
    assert subscriptions.limit_for(None, "questions") == 3
    for f in ("summaries", "quizzes", "flashcards", "cases", "books"):
        assert subscriptions.limit_for(None, f) == 0, f
    tok = web_guest.current_ip.set("203.0.113.77")
    try:
        for _ in range(3):
            subscriptions.consume(gid, "questions")
        try:
            subscriptions.consume(gid, "questions"); raise AssertionError("a 4th free AI question went through")
        except subscriptions.QuotaExceeded:
            pass
    finally:
        web_guest.current_ip.reset(tok)
    assert subscriptions.usage_summary(gid)["limits"]["interactions"] is None
    # a wrong address: a page for a person, JSON for the app
    html = {"Accept": "text/html,application/xhtml+xml"}
    for path in ("/nope", "/webapp/nope", "/plans/x"):
        r = c.get(path, headers=html)
        assert r.status_code == 404 and "find that page" in r.text and "noindex" in r.text, (path, r.text[:200])
        assert r.headers["content-type"].startswith("text/html")
    for path, h in (("/api/nope", html), ("/api/books/zz", html), ("/nope", {"Accept": "*/*"})):
        r = c.get(path, headers=h)
        assert "detail" in r.json(), (path, r.text[:100])


def _marks_and_files():
    """Owner, 24 Dec 2026: highlights, notes, bookmarks and PDF / Anki files are free for everyone (no AI in them)."""
    import flashcards
    import library
    c = TestClient(webapp_api.app, base_url="https://testserver", raise_server_exceptions=False, headers={**GUEST, "X-Deliver": "download"})
    gid = web_guest.new_guest("203.0.113.78")
    c.cookies.set(web_guest.COOKIE_NAME, web_guest.make_cookie(gid))
    assert subscriptions.tier_of(gid) is None
    bid = library.add_book(gid, "Mine", "/x/mine.pdf", 30)
    b = f"/api/books/{bid}"
    before = subscriptions.usage_summary(gid)["usage"]
    assert c.post(f"{b}/notes", json={"text": "remember", "page": 3}).status_code == 200
    hl = {"page": 2, "text": "murmur", "color": "yellow", "anchor": {"s": 1, "so": 0, "e": 1, "eo": 6}}
    r = c.post(f"{b}/highlights", json=hl); assert r.status_code == 200, r.text
    assert c.patch(f"{b}/highlights/{r.json()['id']}", json={"color": "blue"}).status_code == 200
    r = c.post(f"{b}/bookmark", json={"page": 4}); assert r.status_code == 200, r.text
    flashcards.add_cards(gid, bid, "Mine", "Heart", [0], [{"front": "S3?", "back": "Volume overload"}])
    for path, body, magic in ((f"{b}/highlights/export", {}, b"%PDF"), (f"{b}/flashcards/export-pdf", {}, b"%PDF"),
                              (f"{b}/flashcards/export", {}, b"PK"), (f"{b}/summarize/export", {"title": "Heart", "text": "Text"}, b"%PDF")):
        r = c.post(path, json=body); assert r.status_code == 200 and r.content.startswith(magic), (path, r.status_code, r.text[:200])
    pid = c.post("/api/patients", json={"label": "P", "drugs": [{"name": "Warfarin"}, {"name": "Ibuprofen"}]}).json()
    r = c.post(f"/api/patients/{(pid.get('patient') or pid)['id']}/export", json={}); assert r.status_code == 200 and r.content.startswith(b"%PDF"), r.text[:200]
    assert subscriptions.usage_summary(gid)["usage"] == before   # nothing of the AI's was used
    # an hour's limit, for the server's sake; the next person isn't held up
    codes = [c.post(f"{b}/highlights/export", json={}).status_code for _ in range(56)]
    assert codes == [200] * 55 + [429], codes
    webapp_api._export_calls.clear()
    # a plan's texts: no word of exports as a reason to buy; what costs money still needs one
    for t in ("basic", "pro", "max"): assert "export" not in subscriptions.TIERS[t]
    page = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "site", "pages", "plans.html"), encoding="utf-8").read()
    assert "<li>PDF and Anki exports</li>" not in page and "exports are free too" in page
    for f in ("summaries", "quizzes", "flashcards", "cases", "books"): assert subscriptions.limit_for(None, f) == 0, f
    assert c.post(f"{b}/index", json={}).status_code == 402


def _swipe(cdp, x, y, dist):
    """A finger drag from (x, y) by dist pixels, as touch events; then a moment for the scroll to settle."""
    import time
    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
    for i in range(1, 13):
        cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x, "y": y + dist * i / 12}]})
        time.sleep(0.012)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    last = None
    for _ in range(40):            # until the fling has stopped
        time.sleep(0.1)
        now = cdp.send("Runtime.evaluate", {"expression": "scrollY", "returnByValue": True})["result"]["value"]
        if now == last:
            return
        last = now


def _browser(browser, url):
    shots = os.environ.get("SHOTS")
    ctx = browser.new_context(viewport={"width": 390, "height": 780}, is_mobile=True, has_touch=True, device_scale_factor=2)
    page = ctx.new_page(); errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(url)
    # the welcome: three big buttons and a way out
    page.wait_for_selector(".trial-welcome", timeout=15000)
    tws._wait_for(page, "!document.getElementById('splash')")
    keys = page.eval_on_selector_all(".trial-welcome [data-start]", "b => b.map(x => [x.dataset.start, x.getBoundingClientRect().height])")
    assert [k for k, _ in keys] == ["upload", "ix", "calc"] and all(h >= 60 for _, h in keys), keys
    if shots: page.screenshot(path=f"{shots}/welcome.png")
    assert page.evaluate("document.querySelector('.trial-welcome').scrollHeight <= innerHeight")
    assert "maximum-scale" not in page.get_attribute("meta[name=viewport]", "content")
    page.click(".trial-welcome [data-start=calc]")
    tws._wait_for(page, "!document.getElementById('view-calc').hidden && document.querySelectorAll('#calc-list button').length > 20")
    assert not page.query_selector(".trial-welcome")
    cdp = ctx.new_cdp_session(page)
    # the page scrolls normally...
    _swipe(cdp, 195, 500, -400)
    y0 = page.evaluate("scrollY")
    assert y0 > 100, page.evaluate("[scrollY, document.documentElement.scrollHeight, innerHeight, getComputedStyle(document.documentElement).overflow, [...document.querySelectorAll('.sheet-backdrop,.login-sheet,.app-dialog-backdrop,.cover-viewer')].filter(e => !e.hidden).map(e => e.id + e.className)]")
    # ...and stays still under every kind of window, wherever the finger is
    def still(what):
        for y, d in ((60, -300), (60, 200), (650, -300), (650, 300)):
            _swipe(cdp, 195, y, d)
        assert page.evaluate("scrollY") == y0, (what, page.evaluate("scrollY"), y0)
    page.evaluate("openLoginSheet()"); page.wait_for_selector("#login-sheet:not([hidden])"); still("login sheet")
    if shots: page.screenshot(path=f"{shots}/sheet.png")
    inner = page.evaluate("(() => { const c = document.querySelector('#login-sheet .login-card'); return [c.scrollHeight, c.clientHeight]; })()")
    if inner[0] > inner[1] + 60:      # its own content still scrolls
        page.evaluate("document.querySelector('#login-sheet .login-card').scrollTop = 0"); _swipe(cdp, 195, 600, -200)
        assert page.evaluate("document.querySelector('#login-sheet .login-card').scrollTop") > 20
    page.evaluate("closeLoginSheet()")
    page.evaluate("openSelectSearch(document.getElementById('account-specialty'))"); page.wait_for_selector(".sel-search-sheet"); still("specialty picker")
    page.click(".sel-search-close")
    page.evaluate("openForYou()"); still("for you"); page.evaluate("hideActionSheet()")
    page.evaluate("void appDialog('Hello', false)"); still("dialog"); page.click(".app-dialog button[data-v='1']")
    # and scrolls again afterwards
    _swipe(cdp, 195, 500, -300)
    assert page.evaluate("scrollY") > y0
    # a wrong address in the browser
    page.goto(url.split("/webapp")[0] + "/no-such-page")
    if page.query_selector("h1"):
        assert "find that page" in page.inner_text("h1")
        if shots: page.screenshot(path=f"{shots}/404.png")
    assert not errors, errors
    ctx.close()


def test_free_tools():
    _api()
    _marks_and_files()
    exe = tws._chromium()
    if not exe:
        print("no Chromium: the browser part is skipped"); return
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=exe, args=["--no-sandbox"])
        try:
            with_server(browser)
        finally:
            browser.close()


def with_server(browser):
    server, url = tws._serve()
    try:
        _browser(browser, url)
    finally:
        server.should_exit = True


if __name__ == "__main__":
    test_free_tools()
    print("FREE TOOLS OK")
