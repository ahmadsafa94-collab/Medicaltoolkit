"""
The website's first screen in a real browser (owner, 20 Dec 2026: no login wall, free trial first, fast first render):
  1. a first visit starts as a guest at once (no login screen) and its free trial starts (the welcome text);
     Telegram's script and pdf.js are not loaded before the app is up;
  2. a second visitor on the same network is a plain guest (one trial per network), still without a login wall;
  3. someone who asked for the login screen (left guest mode / logged out) gets it, with the free start above the
     login form and no plans wall;
  4. a refused guest start (the guest caps) falls back to the login screen;
  5. the reader's pdf.js loads on demand and opens a PDF;
  6. inside Telegram (launch data in the address) Telegram's script is still loaded before the app reads it.
Run: python test_web_start.py  (prints "WEB START OK"), or with pytest. Needs Playwright's Chromium
(CHROMIUM_PATH, or Playwright's own).
"""
import glob
import io
import os
import shutil
import socket
import tempfile
import threading
import time

_tmp = tempfile.mkdtemp(prefix="tk-webstart-")
os.environ["STORAGE_DIR"] = _tmp
os.environ["ADMIN_USER_IDS"] = "999001"
os.environ.pop("BOOKS_BUCKET", None)
for _name in ("TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY", "VOYAGE_API_KEY"):
    os.environ.setdefault(_name, "123:abc")
from cryptography.fernet import Fernet  # noqa: E402

os.environ.setdefault("BACKUP_KEY", Fernet.generate_key().decode())

import uvicorn  # noqa: E402
from starlette.applications import Starlette  # noqa: E402
from starlette.middleware import Middleware  # noqa: E402
from starlette.responses import Response  # noqa: E402
from starlette.routing import Route  # noqa: E402

import promos  # noqa: E402
import web_guest  # noqa: E402
import webapp_api  # noqa: E402

TG_STUB = """
(function () {
  window.__tgStubLoaded = true;
  var fixed = { platform: "tdesktop", version: "7.0", initData: "", initDataUnsafe: {}, themeParams: {},
                colorScheme: "light", isVersionAtLeast: function () { return true; } };
  function any() {
    return new Proxy(function () {}, {
      get: function (t, k) {
        if (k === Symbol.toPrimitive) return function () { return ""; };
        if (k === "then") return undefined;
        return any();
      },
      apply: function () { return any(); }
    });
  }
  var webApp = new Proxy({}, { get: function (t, k) { return k in fixed ? fixed[k] : any(); } });
  window.Telegram = { WebApp: webApp };
})();
"""


def _pdf_bytes() -> bytes:
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawString(72, 720, "Medical Toolkit reader test")
    c.showPage()
    c.save()
    return buf.getvalue()


async def _test_pdf(request):
    return Response(_pdf_bytes(), media_type="application/pdf")


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _serve():
    app = Starlette(routes=[Route("/api/t/pdf", _test_pdf)] + list(webapp_api.routes),
                    exception_handlers={webapp_api.HTTPException: webapp_api._api_error_handler},
                    middleware=[Middleware(webapp_api.NoCacheStaticMiddleware)])   # with the site's CSP
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    return server, f"http://localhost:{port}/webapp/"


def _chromium():
    path = os.environ.get("CHROMIUM_PATH")
    if not path:
        found = sorted(glob.glob("/opt/pw-browsers/chromium-*/chrome-linux*/chrome"))
        path = found[0] if found else None
    return path


def _wait_for(page, expr, timeout=15000):
    """page.wait_for_function, but by polling page.evaluate: the site's CSP has no 'unsafe-eval'."""
    end = time.time() + timeout / 1000
    while time.time() < end:
        try:
            if page.evaluate(expr):
                return
        except Exception:
            pass                       # mid-navigation
        time.sleep(0.1)
    raise AssertionError(f"timed out waiting for {expr}")


def _visible(page, selector) -> bool:
    return page.eval_on_selector(selector, "el => !el.hidden && !!(el.offsetWidth || el.offsetHeight)")


def test_web_start():
    from playwright.sync_api import sync_playwright
    promos.WEB_TRIALS_PER_DAY = 5
    server, url = _serve()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=_chromium())
            try:
                _check(browser, url)
            finally:
                browser.close()
    finally:
        server.should_exit = True
        shutil.rmtree(_tmp, ignore_errors=True)


def _new_page(browser, telegram_requests=None):
    ctx = browser.new_context()
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    def tg_route(route):
        if telegram_requests is not None:
            telegram_requests.append(route.request.url)
        route.fulfill(status=200, content_type="application/javascript", body=TG_STUB)
    page.route("https://telegram.org/**", tg_route)
    return ctx, page, errors


def _check(browser, url):
    # 1. A first visit: a guest at once, its trial starts, no login screen; nothing heavy loaded up front.
    tg_hits = []
    ctx, page, errors = _new_page(browser, tg_hits)
    page.goto(url)
    page.wait_for_selector(".app-dialog-msg", timeout=15000)
    welcome = page.inner_text(".app-dialog-msg")
    assert "days of Medical Toolkit Basic free" in welcome, welcome
    assert page.evaluate("localStorage.getItem('mtk_web_guest')") == "1", page.evaluate("JSON.stringify(localStorage)")
    assert page.eval_on_selector("#login-sheet", "el => el.hidden"), "the login wall is still shown"
    assert not page.evaluate("document.body.classList.contains('needs-login')")
    assert not tg_hits and page.evaluate("typeof window.Telegram") == "undefined"   # the website skips Telegram's script
    assert page.evaluate("typeof window.pdfjsLib") == "undefined"                   # pdf.js waits for a book
    assert page.evaluate("window.MTK_IN_TELEGRAM") is False
    page.click(".app-dialog button[data-v='1']")
    _wait_for(page, "!document.getElementById('promo-banner').hidden")
    assert "Free Basic trial" in page.inner_text("#promo-banner")
    assert "Log in" in page.inner_text("#btn-account")                              # logging in: a small button
    assert promos._load()["web_day"]["n"] == 1

    # 5. The reader: pdf.js is fetched on demand and opens a PDF (with the site's CSP).
    pages = page.evaluate("openPdfWithRetry('/api/t/pdf', 1).then((pdf) => pdf.numPages)")
    assert pages == 1, pages
    assert page.evaluate("typeof window.pdfjsLib") == "object"
    assert not errors, errors
    ctx.close()

    # 2. A visitor on a network that had all of its trials: a guest without one, still no login wall.
    promos.WEB_TRIALS_PER_NETWORK = 1
    ctx, page, errors = _new_page(browser)
    page.goto(url)
    _wait_for(page, "localStorage.getItem('mtk_web_guest') === '1'")
    _wait_for(page, "!document.getElementById('guest-banner').hidden")
    assert page.eval_on_selector("#login-sheet", "el => el.hidden")
    assert page.eval_on_selector("#promo-banner", "el => el.hidden")
    assert promos._load()["web_day"]["n"] == 1
    assert not errors, errors
    ctx.close()

    # 3. Someone who asked for the login screen: the free start first, then the login form; no plans on it.
    ctx, page, errors = _new_page(browser)
    page.goto(url + "favicon.png")
    page.evaluate("localStorage.setItem('mtk_web_login_wanted', '1')")
    page.goto(url)
    page.wait_for_selector("#login-sheet.is-web-login:not([hidden])", timeout=15000)
    guest_btn = page.inner_text("#login-guest")
    assert "Start free" in guest_btn and "no sign-up" in guest_btn, guest_btn
    assert "3 days of Basic free" in page.inner_text(".guest-limits")
    order = page.evaluate("""() => {
        const all = Array.from(document.querySelectorAll('#login-pane *'));
        return [all.indexOf(document.getElementById('login-guest')), all.indexOf(document.getElementById('login-user'))];
    }""")
    assert order[0] < order[1], order                                               # free start above the login form
    assert not _visible(page, "#login-pane .buy-account")                           # no plans wall
    assert page.evaluate("localStorage.getItem('mtk_web_guest')") is None
    # Choosing the free start from there: a guest again, and the choice is cleared.
    page.click("#login-guest")
    _wait_for(page, "localStorage.getItem('mtk_web_guest') === '1'")
    page.wait_for_load_state("load")
    assert page.evaluate("localStorage.getItem('mtk_web_login_wanted')") is None
    assert not errors, errors
    ctx.close()

    # 4. The guest caps refuse a new guest: the login screen, with no pop-up.
    real_new_guest = web_guest.new_guest

    def refuse(ip):
        raise web_guest.TooManyGuests("Too many guest visits from this network today.")
    web_guest.new_guest = refuse
    try:
        ctx, page, errors = _new_page(browser)
        page.goto(url)
        page.wait_for_selector("#login-sheet.is-web-login:not([hidden])", timeout=15000)
        assert page.eval_on_selector("#plans-sheet", "el => el.hidden")
        assert page.evaluate("localStorage.getItem('mtk_web_guest')") is None
        assert not errors, errors
        ctx.close()
    finally:
        web_guest.new_guest = real_new_guest

    # 6. Inside Telegram (launch data in the address): Telegram's script is loaded before the app reads it.
    tg_hits = []
    ctx, page, errors = _new_page(browser, tg_hits)
    page.goto(url + "#tgWebAppData=x&tgWebAppVersion=7.0&tgWebAppPlatform=tdesktop")
    _wait_for(page, "window.__tgStubLoaded === true")
    assert tg_hits and page.evaluate("window.MTK_IN_TELEGRAM") is True
    assert page.evaluate("tg !== null")                                             # app.js saw it at once
    ctx.close()


if __name__ == "__main__":
    test_web_start()
    print("WEB START OK")
