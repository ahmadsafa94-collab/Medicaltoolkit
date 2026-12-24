"""
Buying a plan on medicaltoolkit.app and inside the bot (owner, 23 Dec 2026), with a stand-in for the shop's
/api/toolkit_site/... (its own test: Medic-ChatBot tests/shoptest/toolkit_checkout_test.py):
  1. the server only passes listed fields on, with the shared key and a hash of the visitor's address (never the address);
     the Telegram id comes only from Telegram's signed data; shop errors reach the page; limits; off without the key;
  2. in a browser (phone): plan, account, method, "country not in the list" with both contacts, the order with its payment
     details (the shop's text can't inject HTML), method change, receipt, reload keeps the order, delivered; wrong link;
  3. an order needs a login (owner, 23 Dec 2026): a new account (its limits, an admin's name, a guest's work) or an old one;
     a logged-in account buys for itself or another one; the bot's buttons open the checkout; the buyer inside the bot is told.
Run: python test_checkout.py  (prints "CHECKOUT OK").  CHECKOUT_SHOTS=<dir> saves pictures.
"""
import asyncio
import json
import os
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = "T" * 43
got, state = [], {"status": "awaiting_receipt", "method": "", "delivered": False, "error": None}
CONTACT = {"telegram": "uptodate_admin", "whatsapp": "447400000000"}
OPTIONS = {"items": [{"id": "mtk_basic_30", "price": 5, "kind": "plan", "tier": "basic", "days": 30},
                     {"id": "mtk_pro_30", "price": 10, "kind": "plan", "tier": "pro", "days": 30},
                     {"id": "mtk_pro_90", "price": 25, "kind": "plan", "tier": "pro", "days": 90},
                     {"id": "mtk_credits_100", "price": 2, "kind": "credits", "credits": 100}],
           "methods": {"international": [{"id": "card", "name": "Visa / Mastercard"}, {"id": "Ria", "name": "Ria"}, {"id": "Newpay", "name": "Newpay"}, {"id": "Cryptocurrency", "name": "Crypto"}],
                       "local": [{"id": "Jordan", "name": "Jordan", "flag": "J", "currency": "JOD"}]}, "contact": CONTACT}


def _order():
    waiting = state["status"] == "awaiting_receipt"
    o = {"order_id": 7, "items": ["1× Basic"], "total": 5.0, "payment_method": state["method"], "status": state["status"],
         "status_text": "S:" + state["status"], "again": False, "can_pay": waiting, "can_change": waiting, "username": "ann",
         "email": "a@b.co", "messages": [], "contact": CONTACT, "delivered": state["delivered"], "new_account": True}
    if waiting:
        o["pay"] = {"amount": "3.53 JOD", "text": "*Bank* `WKS333` <img src=x onerror=alert(1)>\nhttps://pay.example/g_1_MD"}
    o.update(state.get("more") or {})
    return o


class Shop(BaseHTTPRequestHandler):
    def _send(self, status, data):
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        got.append((self.path, dict(self.headers), None))
        self._send(200, {"ok": True, **OPTIONS})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        name = self.path.rsplit("/", 1)[-1]
        got.append((self.path, dict(self.headers), body))
        if state["error"]:
            return self._send(*state["error"])
        if name == "purchases":
            return self._send(200, {"ok": True, "purchases": [{"order_id": 81, "unit": 2, "title": "Medical Toolkit Pro", "total": 24.99,
                                                              "method": "Crypto", "bought_at": "2026-12-20T10:00:00", "payer": "x"}]})
        if name != "order" and body.get("token") != TOKEN:
            return self._send(404, {"ok": False, "error": "Order not found."})
        if name in ("order", "method"):
            state["method"] = body["payment_method"]
        if name == "receipt":
            state["status"] = "awaiting_confirmation"
        if name == "cancel":
            state["status"] = "cancelled"
        self._send(200, {"ok": True, "order": _order(), **({"token": TOKEN} if name == "order" else {})})

    def log_message(self, *a):
        pass


shop = ThreadingHTTPServer(("127.0.0.1", 0), Shop)
threading.Thread(target=shop.serve_forever, daemon=True).start()
os.environ.update(SHOP_API_KEY="tkkey", PANEL_SHOP_URL=f"http://127.0.0.1:{shop.server_port}",
                  WEBAPP_URL="https://medicaltoolkit.app/webapp/")
import test_web_start as tws  # noqa: E402  (a throwaway STORAGE_DIR, the same server and browser helpers)
import accounts  # noqa: E402
import checkout  # noqa: E402
import signup  # noqa: E402
import webapp_api  # noqa: E402


def call(base, name, body=None, headers=None):
    req = urllib.request.Request(base + (name if name[0] == "/" else f"/api/checkout/{name}"), method="GET" if body is None else "POST",
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def _signup_rules(base):
    """/api/web/signup; returns the login of the account buyer1."""
    def new(user, password="Passw0rd!x", email=""):
        return call(base, "/api/web/signup", {"username": user, "password": password, "email": f"{user}@b.co" if email == "" else email})
    real = accounts.is_admin_account
    accounts.is_admin_account = lambda n: n == "the.boss" or real(n)
    try:
        assert new("the.boss")[0] == 400 and accounts.account("the.boss") is None
    finally:
        accounts.is_admin_account = real
    for user, pw in (("ab", "Passw0rd!x"), ("buyer1", "short12"), ("buyer1", ""), ("buyer1", None), ("buyer1", "x" * 129)):
        assert new(user, pw)[0] == 400, (user, pw)
    for mail in (None, " ", "nope", 5, ["a@b.co"], "a b@c.co"):                                # the email is a must
        assert new("buyer1", email=mail)[0] == 400, mail
    assert accounts.account("buyer1") is None
    st, d = new("Buyer1")
    a = accounts.account("buyer1")
    assert st == 200 and d["username"] == "buyer1" and a["access"] == "free" and a["email"] == "buyer1@b.co" and not a.get("signup"), (d, a)
    assert webapp_api.subscriptions.tier_of(accounts.account_data_id("buyer1")) is None      # free: no plan from signing up
    assert accounts.shop_renew_problem(a, "basic", 30) is None
    assert "exists" in new("buyer1")[1]["detail"]
    assert "already uses that email" in new("buyer2", email="BUYER1@b.co")[1]["detail"]         # one account per address
    # typed, not proven: a customer's iMD bonus never goes to it, and it signs nobody in
    import promos
    assert promos._account_for("buyer1@b.co") is None and not accounts.email_held("buyer1@b.co")
    # it gives way to whoever proves the address, buys with it or gets a bonus on it; also from a disabled account
    proven = signup.sign_in("buyer1@b.co", "email", None, "5.5.5.5")
    assert accounts.account("buyer1")["email"] == "buyer1@b.co"            # only once the other account is made
    owner = signup.choose_login(proven["choose"], "the.owner", "Passw0rd!x", None, "5.5.5.5")["username"]
    assert owner != "buyer1" and accounts.account(owner)["email"] == "buyer1@b.co" and accounts.account("buyer1")["email"] is None
    assert accounts.email_held("buyer1@b.co")
    accounts.create_free_login("typed.one", "Passw0rd!x", "shop@b.co")
    accounts.set_disabled("typed.one", True)
    accounts.shop_create("shopper", "Passw0rd!x", "shop@b.co", "basic", 30, "order #77")
    assert accounts.account("shopper")["email"] == "shop@b.co" and accounts.account("typed.one")["email"] is None
    accounts.create_free_login("typed.two", "Passw0rd!x", "gift@b.co")
    key, pw = "k1", "B0nus-pass"
    state, _, _, name = promos._new_account_for("gift@b.co", pw, key, 7)
    again = promos._new_account_for("gift@b.co", pw, key, 7)            # cut off before it was noted: the same account answers
    assert state == again[0] == "applied" and name == again[3] != "typed.two" and accounts.account(name)["email"] == "gift@b.co"
    # a bought account keeps its address
    accounts.release_typed_email("shop@b.co")
    assert accounts.account("shopper")["email"] == "shop@b.co"
    try:
        accounts.create_free_login("late", "Passw0rd!x", "shop@b.co")
        raise AssertionError("took a bought account's address")
    except accounts.AccountError:
        pass
    accounts.set_email("buyer1", "buyer1.new@b.co")
    # limits count an IPv6 line, not each of its addresses
    assert promos.network("2001:db8:1:2:aaaa::1") == promos.network("2001:db8:1:2:bbbb::9") != promos.network("2001:db8:1:3::1")
    assert promos.network("::ffff:1.2.3.4") == promos.network("1.2.3.4") == "1.2.3.4" and promos.network("?") == "?"
    for i in range(signup.NEW_ACCOUNTS_PER_NETWORK - 1):                                     # refused ones didn't count
        assert new(f"more{i}")[0] == 200
    assert new("onemore")[0] == 400 and accounts.account("onemore") is None
    codes = [new("buyer1")[1]["detail"] for _ in range(signup.PASSWORD_TRIES_PER_NETWORK)]
    assert codes[-1].startswith("Too many tries")
    signup._hits.clear()
    return d["token"]


def _signup_code(base):
    """With the email key the address must be confirmed first (owner, 24 Dec 2026)."""
    sent = []
    real, signup._send_code = signup._send_code, lambda mail, code: sent.append((mail, code))
    os.environ["RESEND_API_KEY"] = "re_test"
    try:
        def go(**kw):
            return call(base, "/api/web/signup", {"username": "coded", "password": "Passw0rd!x", "email": "Coded@b.co", "ticket": "", **kw})
        st, d = call(base, "/api/web/signup", {"username": "coded", "password": "Passw0rd!x", "email": "coded@b.co"})
        assert st == 400 and "reload" in str(d) and not sent                       # a page from before the code step
        assert go(username="buyer1")[0] == 400 and go(password="x")[0] == 400 and go(email="nope")[0] == 400
        assert go(email="shop@b.co")[0] == 400 and not sent                        # taken: no email goes out
        accounts.create_free_login("typed.three", "Passw0rd!x", "coded@b.co")      # only typed there: no obstacle
        st, d = go()
        assert st == 200 and set(d) == {"ticket", "email"} and sent[0][0] == "coded@b.co" and accounts.account("coded") is None, d
        code = sent[0][1]
        bad = "000000" if code != "000000" else "111111"
        for kw in ({"code": bad}, {"code": None}, {"code": code, "ticket": "other"}):
            assert go(**{"ticket": d["ticket"], **kw})[0] == 400 and accounts.account("coded") is None, kw
        assert go(ticket=d["ticket"], code=code, username="buyer1")[0] == 400      # a taken name doesn't use the code up
        st, out = go(ticket=d["ticket"], code=code, email="someone.else@b.co")     # the address the code proved counts
        a = accounts.account("coded")
        assert st == 200 and out["token"] and a["email"] == "coded@b.co" and a["signup"] == "email" and not a.get("email_typed"), a
        assert a["access"] == "free" and accounts.account("typed.three")["email"] is None
        assert go(ticket=d["ticket"], code=code, username="coded2")[0] == 400      # once
        assert signup.sign_in("coded@b.co", "email", None, "5.5.5.6")["username"] == "coded"
    finally:
        signup._send_code = real
        del os.environ["RESEND_API_KEY"]
        signup._hits.clear()


def _api(base):
    st, d = call(base, "options")
    assert st == 200 and d["me"] is None and d["items"] == OPTIONS["items"] and d["contact"] == CONTACT, d
    n = len(got)
    call(base, "options")
    assert len(got) == n                                                   # kept for a few seconds
    order = {"item": "mtk_basic_30", "payment_method": "Jordan", "email": "a@b.co", "telegram_id": 5, "ip": "1.2.3.4", "extra": 1,
             "account": {"account_type": "renew", "username": "buyer1", "password": "not passed on"}}
    # nobody orders without a login, nor for an account that doesn't exist yet; nothing reaches the shop
    n = len(got)
    for h in ({}, {"Authorization": "Bearer nope"}, {"X-Telegram-Init-Data": "user=%7B%22id%22%3A5%7D&hash=00"}, {"X-Web-Guest": "1"}):
        assert call(base, "order", order, h)[0] == 401, h
    auth = {"Authorization": "Bearer " + _signup_rules(base)}
    # the account's purchases: only orders applied to it, with what the shop says they were
    assert call(base, "/api/account/purchases")[0] == 401 or call(base, "/api/account/purchases")[0] == 400
    assert call(base, "/api/account/purchases", headers=auth) == (200, {"purchases": [], "partial": False})
    accounts._update("buyer1", lambda a: a.update(shop_orders=["Order #81 unit 2", "Order #80 unit 1"]))
    _, d = call(base, "/api/account/purchases", headers=auth)
    assert got[-1][2] == {"units": [[81, 2], [80, 1]]} and got[-1][1]["X-Shop-Key"] == "tkkey" and not d["partial"]
    assert d["purchases"] == [{"order_id": 81, "unit": 2, "at": None, "title": "Medical Toolkit Pro", "total": 24.99, "method": "Crypto",
                               "bought_at": "2026-12-20T10:00:00"}, {"order_id": 80, "unit": 1, "at": None}], d
    state["error"] = (500, {"ok": False})
    _, d = call(base, "/api/account/purchases", headers=auth)
    assert d["partial"] and [p["order_id"] for p in d["purchases"]] == [81, 80]
    state["error"] = None
    accounts._update("buyer1", lambda a: a.pop("shop_orders"))
    n = len(got)
    _signup_code(base)
    assert call(base, "order", {**order, "account": {"account_type": "new", "username": "x"}}, auth)[0] == 400
    assert call(base, "order", {**order, "account": None}, auth)[0] == 400 and len(got) == n
    d = call(base, "options", None, auth)[1]
    assert d["signed_in"] == "buyer1" and d["me"] == {"username": "buyer1", "email": "buyer1.new@b.co", "plan": False}, d
    # extra credits only for an account with a running plan
    pack = {**order, "item": "mtk_credits_100"}
    assert "running plan" in call(base, "order", pack, auth)[1]["detail"] and len(got) == n
    accounts.shop_create("has.plan", "Passw0rd!x", None, "pro", 30, "order #0")
    assert call(base, "order", {**pack, "account": {"account_type": "renew", "username": "Has.Plan"}}, auth)[0] == 200
    st, d = call(base, "order", order, auth)
    path, h, body = got[-1]
    assert st == 200 and d["token"] == TOKEN and h["X-Shop-Key"] == "tkkey" and path == "/api/toolkit_site/order"
    assert set(body) == {"item", "payment_method", "email", "account", "ip"} and len(body["ip"]) == 32 and "." not in body["ip"], body
    assert body["account"] == {"account_type": "renew", "username": "buyer1"}, body
    # unsigned or false Telegram data is nobody
    assert call(base, "order", order, {**auth, "X-Telegram-Init-Data": "user=%7B%22id%22%3A5%7D&hash=00"})[0] == 200 and "telegram_id" not in got[-1][2]
    real = webapp_api.validate_init_data
    webapp_api.validate_init_data = lambda raw: {"id": 7001, "first_name": "A"}
    try:
        tg = {"X-Telegram-Init-Data": "x"}
        assert call(base, "order", order, tg)[0] == 401                 # in the bot too: a login on the page ...
        assert call(base, "order", order, {**auth, **tg})[0] == 200 and got[-1][2]["telegram_id"] == 7001
        assert accounts.username_for(7001) is None                      # (which leaves the Telegram account as it was)
        accounts.login(7001, "buyer1", "Passw0rd!x")                    # ... or the account the bot is logged in to
        assert call(base, "options", None, tg)[1]["signed_in"] == "buyer1"
        assert call(base, "order", order, tg)[0] == 200 and got[-1][2]["telegram_id"] == 7001
        assert call(base, "options", None, {**tg, "Authorization": "Bearer ended"})[1]["signed_in"] == "buyer1"
        webapp_api.subscriptions.set_blocked(7001, True)
        assert call(base, "order", order, {**auth, **tg})[0] == 403
        webapp_api.subscriptions.set_blocked(7001, False)
        accounts.logout(7001)
        auth = {"Authorization": "Bearer " + accounts.web_login("buyer1", "Passw0rd!x", "1.1.1.1")[0]}   # one device at a time
    finally:
        webapp_api.validate_init_data = real
    assert call(base, "status", {"order_id": 7, "token": "no"}) == (404, {"detail": "Order not found."})
    assert call(base, "options/../x", {})[0] in (404, 405) and call(base, "approve", {})[0] == 404
    state["error"] = (400, {"ok": False, "error": "That username is taken."})
    assert call(base, "order", order, auth) == (400, {"detail": "That username is taken."})
    for err in ((401, {"error": "Unauthorized"}), (500, {"error": "x"})):   # ours to fix: never shown as the visitor's
        state["error"] = err
        assert call(base, "order", order, auth) == (502, {"detail": checkout.UNREACHABLE})
    state["error"] = None
    big = {"order_id": 7, "token": TOKEN, "payer_name": "Ann", "receipts": [{"data": "A" * (3 * 1024 * 1024)}]}
    assert call(base, "receipt", big)[0] == 200
    # only a few uploads at once, per network and in all, refused before the body is read
    ip = "9.9.9.9"
    with checkout.receipt_slot(ip), checkout.receipt_slot(ip):
        for other, ok in ((ip, False), ("8.8.8.8", True)):
            try:
                with checkout.receipt_slot(other):
                    assert ok
            except checkout.CheckoutError as e:
                assert not ok and e.status == 429
    assert not checkout._uploading
    state["status"] = "awaiting_receipt"
    codes = [call(base, "cancel", {"order_id": 7, "token": "x"})[0] for _ in range(31)]
    assert codes == [404] * 30 + [429], codes
    signup._hits.clear()
    os.environ["SHOP_API_KEY"] = ""
    assert call(base, "order", order, auth)[0] == 404
    os.environ["SHOP_API_KEY"] = "tkkey"


def _browser(base):
    from PIL import Image
    from playwright.sync_api import sync_playwright
    shots = os.environ.get("CHECKOUT_SHOTS")
    receipt = os.path.join(tws._tmp, "receipt.jpg")
    Image.new("RGB", (60, 80), "white").save(receipt)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=tws._chromium())
        try:
            ctx = browser.new_context(viewport={"width": 390, "height": 844})
            page = ctx.new_page()
            errors, dialogs = [], []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("dialog", lambda d: (dialogs.append(d.message), d.accept()))
            # a guest of the app first: what they made moves into the new account
            page.goto(base + "/webapp/")
            tws._wait_for(page, "!!me")
            page.goto(base + "/checkout?plan=basic")
            page.wait_for_selector("#co-login:not([hidden])")
            assert not tws._visible(page, "#co-form") and page.get_attribute('[data-mode="new"]', "aria-pressed") == "true"
            if shots:
                os.makedirs(shots, exist_ok=True)
                page.screenshot(path=f"{shots}/login.png", full_page=True)
            for sel, value, want in (("#co-user", "ann", "password"), ("#co-pass", "short", "8 characters")):
                page.fill(sel, value)
                page.click("#co-login-go")
                assert want in page.inner_text("#co-login-error"), want
            page.fill("#co-pass", "Passw0rd!x")
            page.click("#co-login-go")
            assert "email" in page.inner_text("#co-login-error")
            page.click('[data-mode="old"]')
            assert not tws._visible(page, "#f-mail")
            page.click('[data-mode="new"]')
            page.fill("#co-mail", "ann@b.co")
            sent = []
            real, signup._send_code = signup._send_code, lambda mail, code: sent.append(code)
            os.environ["RESEND_API_KEY"] = "re_test"
            page.click("#co-login-go")
            page.wait_for_selector("#co-code-box:not([hidden])")
            assert "ann@b.co" in page.inner_text("#co-code-sent") and not tws._visible(page, "#co-user")
            if shots:
                page.screenshot(path=f"{shots}/code.png", full_page=True)
            page.click("#co-login-go")
            assert "6-digit" in page.inner_text("#co-login-error")
            page.click("#co-code-back")
            assert tws._visible(page, "#co-user") and page.input_value("#co-mail") == "ann@b.co"
            page.click("#co-login-go")
            page.wait_for_selector("#co-code-box:not([hidden])")
            assert len(sent) == 1                      # the same address: its code still works, no second email
            page.click("#co-code-again")
            page.wait_for_selector("text=New code sent")
            assert len(sent) == 2
            page.fill("#co-code", "000000" if sent[-1] != "000000" else "111111")
            page.click("#co-login-go")
            page.wait_for_selector("text=That code isn't right")
            assert page.inner_text("#co-login-go") == "Confirm and continue"
            page.fill("#co-code", sent[-1])
            page.click("#co-login-go")
            page.wait_for_selector("#co-form:not([hidden])")
            signup._send_code = real
            del os.environ["RESEND_API_KEY"]
            assert accounts.account("ann")["signup"] == "email"
            assert page.input_value("#co-email") == "ann@b.co"                 # the order's email starts as the account's
            assert page.inner_text("#co-name") == "ann" and accounts.account("ann")["access"] == "free"
            assert page.evaluate("localStorage.getItem('mtk_web_guest') === null && !!localStorage.getItem('mtk_web_token')")
            assert not [c for c in ctx.cookies() if c["name"] == webapp_api.web_guest.COOKIE_NAME and c["value"]]
            # every method shows its logo (a later one its first letter), a country its flag
            page.wait_for_selector('[data-method="card"] img')
            assert page.locator('[data-method="card"] img').count() == 2 and page.locator('[data-method="Ria"] img').count() == 1
            assert page.inner_text('[data-method="Newpay"] .co-logo') == "N" and page.locator('[data-method="Jordan"] img').count() == 0
            tws._wait_for(page, "[...document.querySelectorAll('.co-logo')].every(i => i.tagName !== 'IMG' || i.naturalWidth > 0)")
            if shots:
                page.screenshot(path=f"{shots}/form.png", full_page=True)
            assert page.get_attribute('[data-item="mtk_basic_30"]', "aria-pressed") == "true"
            assert not tws._visible(page, "#co-contact")
            page.click("#co-notlisted")
            links = page.eval_on_selector_all("#co-contact a", "a => a.map(x => [x.href, x.textContent])")
            assert links[0] == ["https://t.me/uptodate_admin", "Telegram@uptodate_admin"], links
            assert links[1][0].startswith("https://wa.me/447400000000") and "+44 7400 000000" in links[1][1], links
            assert page.evaluate("document.documentElement.scrollWidth") <= 390
            assert not tws._visible(page, "#co-packs-box")                 # no plan yet: no extra credits
            page.click('[data-item="mtk_basic_30"]')
            page.click('#co-who input[value="renew"]')
            page.fill("#co-email", "")
            for sel, value, want in (("#co-for", "", "username"), ("#co-for", "buyer1", "email")):
                page.fill(sel, value)
                page.click("#co-submit")
                assert want in page.inner_text("#co-error"), want
            page.click('#co-who input[value="me"]')
            for sel, value, want in (("#co-email", "a@b.co", "pay"),):
                page.fill(sel, value)
                page.click("#co-submit")
                assert want in page.inner_text("#co-error"), want
            page.click('[data-method="Jordan"]')
            n = len(got)
            page.click("#co-submit")
            page.wait_for_selector("#co-order:not([hidden])")
            sent = [g for g in got[n:] if g[0].endswith("/order")]
            assert len(sent) == 1 and sent[0][2]["account"] == {"account_type": "renew", "username": "ann"}
            text = page.inner_text("#co-order")
            assert "3.53 JOD" in text and "<img src=x" in text and page.locator("#co-order img").count() == 0, text
            assert page.inner_text(".co-copy") == "WKS333" and page.locator('a[href="https://pay.example/g_1_MD"]').count() == 1
            if shots:
                os.makedirs(shots, exist_ok=True)
                page.screenshot(path=f"{shots}/order.png", full_page=True)
            # the screenshot is asked for at the top, in red, before the payment details
            assert "take a screenshot" in page.inner_text(".co-shot")
            assert page.evaluate("document.querySelector('.co-shot').getBoundingClientRect().top < document.querySelector('.co-amount').getBoundingClientRect().top")
            # with a button to the payment page the address isn't written out as well
            link = "https://pay.example/g_1_MD"
            state["more"] = {"pay": {"amount": "$5.00", "link": link, "text": f"1. Open the payment link below\n2. Pay\n\nPayment link: {link}"}}
            page.reload()
            page.wait_for_selector("text=Open the payment page")
            body = page.inner_text("#co-order")
            assert link not in body and "Payment link:" not in body and "2. Pay" in body, body
            assert page.locator(f'a[href="{link}"]').count() == 1
            if shots:
                page.screenshot(path=f"{shots}/pay.png", full_page=True)
            state["more"] = None
            # crypto: the transaction ID instead of the payer's name
            page.click("text=Choose another payment method")
            page.click('.co-change [data-method="Cryptocurrency"]')
            page.wait_for_selector("text=Transaction ID (TXID)")
            assert "Full name" not in page.inner_text("#co-order")
            page.set_input_files("#co-files", receipt)
            page.fill("#co-payer", "abc")
            page.click("text=Send my receipt")
            assert "TXID" in page.inner_text(".co-error.dyn")
            page.fill("#co-payer", "https://tronscan.org/#/transaction/0x" + "a" * 64 + "?lang=en")
            page.click("text=Send my receipt")
            page.wait_for_selector("text=S:awaiting_confirmation")
            assert got[-1][2]["payer_name"] == "TXID: 0x" + "a" * 64 and len(got[-1][2]["receipts"]) == 1
            state["status"] = "awaiting_receipt"
            page.reload()
            page.click("text=Choose another payment method")
            page.click('.co-change [data-method="Ria"]')
            page.wait_for_selector("text=Pay with Ria")
            page.reload()                                                  # the open order is still there
            page.wait_for_selector("text=After you paid")
            page.click("text=Send my receipt")
            assert "full name" in page.inner_text(".co-error.dyn")
            page.fill("#co-payer", "Ann Lee")
            page.set_input_files("#co-files", receipt)
            page.click("text=Send my receipt")
            page.wait_for_selector("text=S:awaiting_confirmation")
            assert got[-1][2]["payer_name"] == "Ann Lee" and len(got[-1][2]["receipts"][0]["data"]) > 100
            state.update(status="delivered", delivered=True)
            page.click("text=Refresh")
            page.wait_for_selector("text=Open Medical Toolkit")
            page.reload()                                                  # a finished order gives way to the plans
            page.wait_for_selector("#co-form:not([hidden])")
            # the emailed link opens the order and leaves the address; a wrong one says so
            page2 = browser.new_context().new_page()
            page2.goto(f"{base}/checkout#order=7.{TOKEN}")
            page2.wait_for_selector("text=Order #7")
            assert page2.url == base + "/checkout"
            # details asked again: a new account's form with the owner's note; then a login sent by hand is shown
            state.update(status="paid", delivered=False, more={"need_details": {"fulfilment_id": 3, "new_account": True, "note": "Pick another username"}})
            page2.click("text=Refresh")
            page2.wait_for_selector("text=Pick another username")
            form = page2.locator("#co-order .co-form2")
            assert form.locator("input").count() == 3 and form.locator('input[type="email"]').input_value() == "a@b.co"
            form.locator('input[type="text"]').fill("ann2")
            form.locator('input[type="password"]').fill("Passw0rd!x")
            state.update(status="delivered", delivered=True, more={"login": "Username: ann77\nPassword: By-hand1"})
            form.locator("button").click()
            page2.wait_for_selector("text=Your login")
            assert got[-1][2]["account_type"] == "new" and got[-1][2]["fields"] == {"username": "ann2", "password": "Passw0rd!x", "email": "a@b.co"}, got[-1][2]
            assert "By-hand1" in page2.inner_text(".co-login")
            # a browser that keeps nothing still opens the link's order
            ctx5 = browser.new_context()
            ctx5.add_init_script("Object.defineProperty(window, 'localStorage', {get() { throw new Error('blocked'); }})")
            page5 = ctx5.new_page()
            page5.goto(f"{base}/checkout#order=7.{TOKEN}")
            page5.wait_for_selector("text=Order #7")
            page3 = browser.new_context().new_page()
            page3.goto(f"{base}/checkout#order=7.{'x' * 43}")
            page3.wait_for_selector("text=That order wasn't found.")
            assert not errors and not dialogs, (errors, dialogs)
            # a login that ended: asked again, on the Log in side; the plan chosen stays
            for ended in ("ended",):
                page.evaluate("t => { localStorage.setItem('mtk_web_token', t); localStorage.removeItem('mtk_orders'); }", ended)
                page.goto(base + "/checkout?plan=max")
                page.wait_for_selector("#co-login:not([hidden])")
                assert page.get_attribute('[data-mode="old"]', "aria-pressed") == "true"
                page.fill("#co-user", "ann")
                page.fill("#co-pass", "wrong-one")
                page.click("#co-login-go")
                page.wait_for_selector("text=Wrong username or password")
                # forgot password: a code to the account's address, a new password, logged in with it
                sent = []
                real, signup._send_code = signup._send_code, lambda mail, code, reset: sent.append((mail, code, reset))
                os.environ["RESEND_API_KEY"] = "re_test"
                page.click("#co-forgot-open")
                assert page.input_value("#co-forgot-who") == "ann" and not tws._visible(page, "#co-user") and not tws._visible(page, "#co-login-go")
                if shots:
                    page.screenshot(path=f"{shots}/forgot.png", full_page=True)
                page.click("#co-forgot-back")
                assert tws._visible(page, "#co-user") and not tws._visible(page, "#co-forgot")
                page.click("#co-forgot-open")
                page.fill("#co-forgot-who", "nobody.here")
                page.press("#co-forgot-who", "Enter")
                page.wait_for_selector("text=No account has that username")
                page.fill("#co-forgot-who", "ann")
                page.click("#co-forgot-go")
                page.wait_for_selector("#co-forgot-set:not([hidden])")
                assert sent[0][0] == "ann@b.co" and sent[0][2] == "ann" and "a***@b.co" in page.inner_text("#co-forgot-sent")
                page.fill("#co-forgot-code", sent[0][1])
                page.fill("#co-forgot-pass", "New-pass-1")
                if shots:
                    page.screenshot(path=f"{shots}/newpass.png", full_page=True)
                page.click("#co-forgot-go")
                page.wait_for_selector("#co-form:not([hidden])")
                signup._send_code = real
                del os.environ["RESEND_API_KEY"]
                accounts.reset_password("ann", "Passw0rd!x")                     # signed out again, as at the start
                page.reload()
                page.wait_for_selector("#co-login:not([hidden])")
                page.fill("#co-user", "ann")
                page.fill("#co-pass", "Passw0rd!x")
                page.click("#co-login-go")
                page.wait_for_selector("#co-form:not([hidden])")
            # where nothing can be saved the login still holds for this page
            page5.goto(base + "/checkout")
            page5.wait_for_selector("#co-login:not([hidden])")
            page5.click('[data-mode="old"]')
            page5.fill("#co-user", "ann")
            page5.fill("#co-pass", "Passw0rd!x")
            page5.click("#co-login-go")
            page5.wait_for_selector("#co-form:not([hidden])")
            assert not errors, errors
            # a logged-in account buys for itself
            accounts.shop_create("doc.lee", "Passw0rd!x", "doc@b.co", "basic", 30, "order #1")
            tok, _ = accounts.web_login("doc.lee", "Passw0rd!x", "1.1.1.1")
            ctx4 = browser.new_context()
            page4 = ctx4.new_page()
            page4.goto(base + "/terms")
            page4.evaluate("t => localStorage.setItem('mtk_web_token', t)", tok)
            page4.goto(base + "/checkout")
            page4.wait_for_selector("#co-form:not([hidden])")
            assert page4.is_checked('#co-who input[value="me"]') and page4.input_value("#co-email") == "doc@b.co"
            assert not tws._visible(page4, "#f-user")
            page4.goto(base + "/checkout?plan=credits")                    # "Add credits" in the account screen
            page4.wait_for_selector('#co-packs [aria-pressed="true"]')
            assert page4.is_visible("#co-packs-box") and page4.locator('#co-plans [aria-pressed="true"]').count() == 0
            page4.click("#co-switch")                                      # another login, or back
            assert not tws._visible(page4, "#co-other-ways")
            page4.click("#co-login-cancel button")
            assert tws._visible(page4, "#co-packs-box")                    # it has a plan
            # the login ends while ordering for another account: after logging in again the order is as it was
            page4.click('#co-who input[value="renew"]')
            page4.fill("#co-for", "buyer1")
            page4.click('[data-method="Ria"]')
            page4.evaluate("localStorage.setItem('mtk_web_token', 'ended')")
            page4.click("#co-submit")
            page4.wait_for_selector("#co-login:not([hidden])")
            assert "Log in" in page4.inner_text("#co-login-error") and page4.input_value("#co-user") == "doc.lee"
            page4.fill("#co-pass", "Passw0rd!x")
            page4.click("#co-login-go")
            page4.wait_for_selector("#co-form:not([hidden])")
            assert page4.is_checked('#co-who input[value="renew"]') and page4.input_value("#co-for") == "buyer1"
            tok = page4.evaluate("localStorage.getItem('mtk_web_token')")
            assert tws._visible(page4, "#co-form") and not tws._visible(page4, "#co-login")
            # back from signing in with Google or an emailed code; no other address is followed
            for at, want in (("/checkout?plan=max", "/checkout?plan=max"), ("https://evil.example/", "/webapp/")):
                page4.goto(base + "/webapp/")
                tws._wait_for(page4, "!!me")
                page4.evaluate("([at, tok]) => { sessionStorage.setItem('mtk_after_login', at); signedIn({ token: tok }); }", [at, tok])
                page4.wait_for_url("**" + want.replace("?", "\\?") if "?" in want else "**" + want)
            # the app's Buy a plan button leads here
            page4.goto(base + "/webapp/")
            tws._wait_for(page4, "!!me")
            page4.evaluate("showPlansSheet('', '')")
            tws._wait_for(page4, "!!document.querySelector('[data-buy-buttons] [data-checkout]')")
            page4.evaluate("document.querySelector('#plans-sheet [data-checkout]').click()")
            page4.wait_for_url("**/checkout")
        finally:
            browser.close()


def _bot():
    import keyboards
    rows = keyboards.my_plan_kb("MedicAccounts_bot", "Medic SalesBot").inline_keyboard
    assert rows[0][0].web_app.url == "https://medicaltoolkit.app/checkout" and rows[1][0].url == "https://t.me/MedicAccounts_bot"
    told = []

    async def fake(chat, texts):
        told.append((chat, texts))

    async def run():
        real, webapp_api._send_texts = webapp_api._send_texts, fake
        try:
            for body in ({"buyer_id": 7001, "tell_buyer": True}, {"buyer_id": 7001}, {"tell_buyer": True}, {"buyer_id": "x", "tell_buyer": True}):
                await webapp_api._tell_buyer(body, "ready")
            await asyncio.sleep(0.05)
        finally:
            webapp_api._send_texts = real
    asyncio.run(run())
    assert told == [(7001, ["ready"])], told
    assert "tap Log in" in webapp_api._login_hint({"buyer_id": 7001}, "has.plan")
    accounts.login(7001, "has.plan", "Passw0rd!x")
    assert webapp_api._login_hint({"buyer_id": 7001}, "has.plan") == ""


def _sizes():
    assert webapp_api._LARGER_BODY_PATHS["/api/checkout/receipt"] == checkout.RECEIPT_MAX_BODY   # only receipts may be large
    assert not any(p.startswith("/api/checkout/") and p != "/api/checkout/receipt" for p in webapp_api._LARGER_BODY_PATHS)


def test_checkout():
    _sizes()
    server, url = tws._serve()
    base = url[: -len("/webapp/")]
    try:
        _api(base)
        _browser(base)
        _bot()
    finally:
        server.should_exit = True
        shop.shutdown()


if __name__ == "__main__":
    test_checkout()
    print("CHECKOUT OK")
