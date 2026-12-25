"""
Free accounts with Google or an emailed code (signup.py; owner, 22 Dec 2026).
  1. nothing is offered without keys; codes: right one once, wrong ones, expiry, tries, another browser's ticket, limits;
  2. a guest on the trial signs up: their book, cards and the rest of the trial move in, the specialty library stays
     locked, the hourly cleanup never deletes their files; signing in again finds the same account, no second trial;
  3. bought, admin and disabled accounts are refused; a failed move is tried again; network limits;
  4. buying with a free account's email never opens it; a plan bought for the free account keeps everything in it, and
     trial use isn't charged to the plan;
  5. Google: state, cookie, nonce, audience, expiry, unverified email, one use;
  6. in the browser: email and Google sign-up from the trial, the free account after its trial, a cancelled Google.
Run: python test_signup.py  (prints "SIGNUP OK"). SIGNUP_SHOTS=dir saves screenshots.
"""
import base64
import http.server
import json
import os
import shutil
import threading
import time
from urllib.parse import parse_qs, urlparse

import test_web_start as ws

import accounts
import config
import cost_ledger
import flashcards
import library
import promos
import signup
import subscriptions

SHOTS = os.environ.get("SIGNUP_SHOTS")
SENT, CLAIMS, TOKEN_FORMS, ANSWER = [], {}, [], {"cancel": False}


class _Stub(http.server.BaseHTTPRequestHandler):
    """The email service and Google's token address."""

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        if self.path == "/emails":
            SENT.append(json.loads(body))
            out = {"id": "1"}
        else:
            TOKEN_FORMS.append({k: v[0] for k, v in parse_qs(body).items()})
            out = {"id_token": "x." + base64.urlsafe_b64encode(json.dumps(CLAIMS).encode()).decode().rstrip("=") + ".y"}
        raw = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        """Google's sign-in page: straight back, signed in or cancelled."""
        q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
        CLAIMS.clear()
        CLAIMS.update({"aud": "cid", "iss": "accounts.google.com", "exp": time.time() + 600, "nonce": q["nonce"],
                       "email": "browser.google@gmail.com", "email_verified": True})
        self.send_response(302)
        self.send_header("Location", f"{q['redirect_uri']}?state={q['state']}&" + ("error=access_denied" if ANSWER["cancel"] else "code=abc"))
        self.end_headers()

    def log_message(self, *a):
        pass


def _fails(fn, *args, text=None):
    try:
        fn(*args)
    except (signup.SignupError, accounts.AccountError) as e:
        assert text is None or text in str(e), str(e)
        return str(e)
    raise AssertionError(f"{fn.__name__}{args} should have been refused")


def _code():
    return SENT[-1]["subject"].split()[0]


def _reset():
    signup._hits.clear()


def _guest(ip, book=True):
    gid = ws.web_guest.new_guest(ip)
    promos.on_web_visit(gid, ip)
    path = None
    if book:
        folder = os.path.join(ws._tmp, str(gid), "library")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "Mine.pdf")
        with open(path, "wb") as f:
            f.write(ws._pdf_bytes())
        bid = library.add_book(gid, "My textbook", path, 1)
        flashcards.add_cards(gid, bid, "My textbook", "One", [0], [{"front": "Q", "back": "A"}])
    return gid, path


def _refused(fn, *args):
    try:
        fn(*args)
    except accounts.AccountError:
        return
    raise AssertionError(f"accepted: {args}")


def _in(email, how, gid, ip):
    """Signs in; a new address then chooses its username and password."""
    out = signup.sign_in(email, how, gid, ip)
    if "choose" not in out:
        return out
    assert set(out) == {"choose", "email", "guest_moved"} and not accounts.email_in_use(email)      # nothing made yet
    return signup.choose_login(out["choose"], "my." + email.split("@")[0], "Pw-12345", gid, ip)


def check_choosing():
    """A new address picks its own username and password (owner, 24 Dec 2026)."""
    accounts.create_account("taken", "Pw-12345")
    t = signup.sign_in("own@example.com", "email", None, "4.4.4.1")["choose"]
    for user, pw in (("taken", "Pw-12345"), ("", "Pw-12345"), ("my own", "Pw-12345"), ("own1", "short"), ("own1", None), ("own1", "x" * 129)):
        _refused(signup.choose_login, t, user, pw, None, "4.4.4.1")
    assert not accounts.email_in_use("own@example.com")
    for bad in ("other", "", None):
        _fails(signup.choose_login, bad, "own1", "Pw-12345", None, "4.4.4.1", text="start again")
    twin = signup.sign_in("own@example.com", "email", None, "4.4.4.1")["choose"]
    out = signup.choose_login(t, "Own1", "Pw-12345", None, "4.4.4.1")
    assert out["created"] and out["username"] == "own1" and accounts.account("own1")["signup"] == "email"
    assert accounts.web_login("own1", "Pw-12345", "4.4.4.2")[0]                    # logs in with them later
    assert _in("own@example.com", "email", None, "4.4.4.2")["username"] == "own1"  # and still with a code
    _fails(signup.choose_login, t, "own2", "Pw-12345", None, "4.4.4.1", text="start again")     # once
    _refused(signup.choose_login, twin, "own2", "Pw-12345", None, "4.4.4.1")       # the address has its account by now
    t = signup.sign_in("late2@example.com", "google", None, "4.4.4.1")["choose"]
    signup._chosen[t]["until"] = time.time() - 1
    _fails(signup.choose_login, t, "own3", "Pw-12345", None, "4.4.4.1", text="start again")
    _reset()


def check_forgot():
    """Forgot password: a code to the account's own address (owner, 24 Dec 2026)."""
    key = os.environ.pop("RESEND_API_KEY", None)
    _fails(signup.reset_start, "x", "3.3.3.1", text="isn't available")
    os.environ["RESEND_API_KEY"] = key or "re_test"
    accounts.shop_create("lost.one", "Old-12345", "lost@example.com", "pro", 30, "Order #5 unit 1")
    accounts.create_account("no.mail", "Old-12345")
    accounts.create_account("off.one", "Old-12345", "", "off@example.com")
    accounts.set_disabled("off.one", True)
    accounts.create_account("chief", "Old-12345", "", "chief@example.com")
    accounts._update("chief", lambda a: a.update(telegram_id=999001))
    n = len(SENT)
    for who in ("nobody", "nobody@example.com", "", None, "no.mail", "off.one", "off@example.com", "chief", "chief@example.com", ["lost.one"]):
        _refused(signup.reset_start, who, "3.3.3.1")
    assert len(SENT) == n
    accounts.login(777123, "lost.one", "Old-12345")
    old = accounts.web_login("lost.one", "Old-12345", "3.3.3.9")[0]
    for _ in range(12):
        _refused(accounts.web_login, "lost.one", "wrong", f"3.3.4.{_}")
    out = signup.reset_start(" Lost@Example.com ", "3.3.3.1")
    assert out["email"] == "l***@example.com" and SENT[-1]["to"] == ["lost@example.com"] and "lost.one" in SENT[-1]["text"]
    code, bad = _code(), "000000" if _code() != "000000" else "111111"
    _refused(signup.reset_finish, out["ticket"], code, "short")                    # doesn't use the code up
    _fails(signup.reset_finish, out["ticket"], bad, "New-12345", text="isn't right")
    _fails(signup.email_check, out["ticket"], code, text="expired")                # a reset code signs nobody in
    assert signup.reset_finish(out["ticket"], code, "New-12345") == {"username": "lost.one"}
    _fails(signup.reset_finish, out["ticket"], code, "New-99999", text="expired")  # once
    assert accounts.web_session(old) is None and accounts.linked_account(777123) is None       # signed out everywhere, Telegram too
    _refused(accounts.web_login, "lost.one", "Old-12345", "3.3.3.8")
    assert accounts.web_login("lost.one", "New-12345", "3.3.3.7")[1] == "lost.one"
    t = signup.email_start("lost@example.com", "3.3.3.1")
    _fails(signup.reset_finish, t, _code(), "New-99999", text="expired")           # nor a sign-in code resets
    out = signup.reset_start("LOST.ONE", "3.3.3.1")
    accounts.set_email("lost.one", "moved@example.com")
    _refused(signup.reset_finish, out["ticket"], _code(), "New-99999")             # the address is no longer its own
    assert accounts.web_login("lost.one", "New-12345", "3.3.3.7")
    _reset()


def _change(name, what, value="", ip="2.2.2.1", token=None, tg=None, password=None):
    """The whole change, its code (or codes) read from the emails."""
    out = signup.change_start(name, what, value, password, ip)
    while "ticket" in out:
        assert SENT[-1]["to"] == [out["email"]]
        out = signup.change_finish(name, out["ticket"], _code(), password, ip, token, tg)
    return out


def check_changes():
    """My account: another username, email or password, each with a code (owner, 24 Dec 2026)."""
    note = "Order #70 unit 7"
    accounts.shop_create("mia", "Old-12345", "mia@example.com", "max", 30, note)
    accounts.create_account("other", "Old-12345", "", "other@example.com")
    uid = accounts.account_data_id("mia")
    limit, accounts.device_limit = accounts.device_limit, lambda name: 5          # the plans allow one: room for a second to be signed out
    here, there = (accounts.web_login("mia", "Old-12345", "2.2.2.9")[0] for _ in range(2))
    accounts.login(777321, "mia", "Old-12345")
    # refused before any email
    n = len(SENT)
    for what, value in (("username", "other"), ("username", "MIA"), ("username", "a"), ("username", None), ("email", "other@example.com"),
                        ("email", "mia@example.com"), ("email", "nope"), ("email", ""), ("email", ["x@y.co"]), ("tier", "max"), (None, "")):
        _fails(signup.change_start, "mia", what, value, None, "2.2.2.1")
    assert len(SENT) == n
    _reset()
    # the code goes to the address on the account, names the change, and does only that, for that account
    out = signup.change_start("mia", "username", "Mia.K", None, "2.2.2.1")
    code = _code()
    assert out["email"] == "mia@example.com" and SENT[-1]["to"] == ["mia@example.com"] and "username to mia.k" in SENT[-1]["text"]
    _fails(signup.email_check, out["ticket"], code, text="expired")
    _fails(signup.reset_finish, out["ticket"], code, "New-12345", text="expired")
    _fails(signup.change_finish, "other", out["ticket"], code, None, "2.2.2.1", None, None, text="expired")
    _fails(signup.change_finish, "mia", out["ticket"], "000000" if code != "000000" else "111111", None, "2.2.2.1", None, None, text="isn't right")
    done = signup.change_finish("mia", out["ticket"], code, None, "2.2.2.1", None, None)
    assert done == {"done": "username", "username": "mia.k", "email": "mia@example.com"}
    _fails(signup.change_finish, "mia.k", out["ticket"], code, None, "2.2.2.1", None, None, text="expired")          # once
    t = signup.email_start("mia@example.com", "2.2.2.1")
    _fails(signup.change_finish, "mia.k", t, _code(), None, "2.2.2.1", None, None, text="expired")   # a sign-in code changes nothing
    # everything came along; the old name stays the account's own
    assert accounts.account_data_id("mia.k") == uid and accounts.web_session(here)["username"] == "mia.k"
    assert accounts.username_for(777321) == "mia.k" and accounts.username_for(uid) == "mia.k" and "mia" not in accounts._load()
    assert '"login"' in open(os.path.join(accounts._LOG_DIR, "mia.k.jsonl")).read()
    _refused(accounts.create_account, "mia", "Old-12345")
    _refused(accounts.check_free_login, "mia", "Old-12345", "new@example.com")
    _fails(signup.change_start, "other", "username", "mia", None, "2.2.2.1")
    assert accounts.free_username_for_email("mia@x.co") == "mia2"
    assert accounts.web_login("mia", "Old-12345", "2.2.2.9")[1] == "mia.k"
    # an order placed under the old name still arrives, once
    assert accounts.shop_create("mia", "Old-12345", "mia@example.com", "max", 30, note) ["again"]
    end = accounts.account("mia.k")["expires_at"]
    assert accounts.shop_renew("mia", "max", 30, "Order #71 unit 8")["changed"] and accounts.account("mia.k")["expires_at"] == end + 30 * 86400
    assert not accounts.shop_renew("mia.k", "max", 30, "Order #71 unit 8")["changed"]
    assert accounts.shop_credits_claim("mia", "Order #72 unit 9")
    subscriptions.add_extra_credits(100, username="mia", order="Order #72 unit 9")
    accounts.shop_credits_done("mia", "Order #72 unit 9", True)
    assert not accounts.shop_credits_claim("mia.k", "Order #72 unit 9") and accounts.account("mia.k")["extra_credits"] >= 100
    _refused(accounts.shop_renew, "other", "max", 30, "Order #71 unit 8")
    assert [(p["order_id"], p["unit"]) for p in accounts.purchases("mia.k")] == [(72, 9), (71, 8), (70, 7)] and not accounts.purchases("other")
    # back to the old name, and no more than three in a month
    assert _change("mia.k", "username", "mia")["username"] == "mia" and accounts.account("mia")["old_names"] == ["mia.k"]
    _change("mia", "username", "mia3")
    _fails(signup.change_start, "mia3", "username", "mia4", None, "2.2.2.1")
    _reset()
    # an email needs both codes: the old address allows it, the new one proves itself
    out = signup.change_start("mia3", "email", " Mia.New@Example.com ", None, "2.2.2.1")
    assert out["step"] == "code" and SENT[-1]["to"] == ["mia@example.com"]
    out = signup.change_finish("mia3", out["ticket"], _code(), None, "2.2.2.1", None, None)
    assert out["step"] == "new" and out["email"] == "mia.new@example.com" == SENT[-1]["to"][0] and accounts.account("mia3")["email"] == "mia@example.com"
    late, late_code = out["ticket"], _code()
    _fails(signup.email_check, late, late_code, text="expired")
    assert signup.change_finish("mia3", late, late_code, None, "2.2.2.1", None, None)["email"] == "mia.new@example.com"
    assert _in("mia.new@example.com", "email", None, "2.2.2.5")["username"] == "mia3"      # proven: it signs in by code
    out = signup.change_start("mia3", "password", "", None, "2.2.2.1")
    stale, stale_code = out["ticket"], _code()
    _change("mia3", "email", "mia.last@example.com")
    _fails(signup.change_finish, "mia3", stale, stale_code, "New-12345", "2.2.2.1", None, None, text="has changed")   # sent to the address before
    # a password: this device stays, the others are out
    here = accounts.web_login("mia3", "Old-12345", "2.2.2.9")[0]
    out = signup.change_start("mia3", "password", "", None, "2.2.2.1")
    code = _code()
    _fails(signup.change_finish, "mia3", out["ticket"], code, "short", "2.2.2.1", here, None)        # doesn't use the code up
    signup.change_finish("mia3", out["ticket"], code, "New-12345", "2.2.2.1", here, None)
    assert accounts.web_session(here) and accounts.web_session(there) is None and accounts.linked_account(777321) is None
    _refused(accounts.web_login, "mia3", "Old-12345", "2.2.2.8")
    accounts.login(777321, "mia3", "New-12345")
    _change("mia3", "password", password="New-67890", tg=777321)
    assert accounts.username_for(777321) == "mia3" and accounts.web_session(here) is None
    accounts.device_limit = limit
    accounts.shop_create("mia", "Old-12345", "mia@example.com", "max", 30, note)            # the order sent again: their own password stays
    assert accounts.password_matches("mia3", "New-67890")
    # no address yet: only one can be added, with the password
    accounts.create_account("bare", "Old-12345")
    for what in ("username", "password"):
        _fails(signup.change_start, "bare", what, "bare2", "Old-12345", "2.2.2.1", text="Add an email")
    _fails(signup.change_start, "bare", "email", "bare@example.com", "wrong", "2.2.2.1", text="isn't your password")
    out = signup.change_start("bare", "email", "bare@example.com", "Old-12345", "2.2.2.1")
    assert out["step"] == "new" and SENT[-1]["to"] == ["bare@example.com"]
    signup.change_finish("bare", out["ticket"], _code(), None, "2.2.2.1", None, None)
    assert accounts.account("bare")["email"] == "bare@example.com"
    _reset()
    # the owner's own login isn't changed here; no emails, no changes
    accounts.create_account("boss2", "Old-12345", "", "boss2@example.com")
    accounts._update("boss2", lambda a: a.update(telegram_id=999001))
    for what, value in (("username", "boss3"), ("email", "b3@example.com"), ("password", "")):
        _fails(signup.change_start, "boss2", what, value, None, "2.2.2.1")
    key = os.environ.pop("RESEND_API_KEY")
    _fails(signup.change_start, "mia3", "password", "", None, "2.2.2.1", text="aren't available")
    os.environ["RESEND_API_KEY"] = key
    for _ in range(signup.CHANGES_PER_HOUR):
        _fails(signup.change_start, "mia3", "username", "other", None, "2.2.2.1")
    _fails(signup.change_start, "mia3", "username", "free.name", None, "2.2.2.1", text="Too many")
    _reset()


def check_forgot_unlocks(base):
    """Locked out by wrong tries, then a reset through the page's address: the new password works at once."""
    import httpx
    accounts.create_account("locked", "Old-12345", "", "locked@example.com")
    post = lambda path, **body: httpx.post(base + path, json=body, headers={"X-Real-IP": "3.9.9.9"}, timeout=20, trust_env=False)
    for _ in range(12):
        r = post("/api/web/login", username="locked", password="wrong")
    assert "Too many wrong attempts" in r.text
    accounts._fails_tg[555].extend([time.time()] * 9)
    d = post("/api/web/forgot", who="locked").json()
    assert set(d) == {"ticket", "email"}
    assert "Too many wrong attempts" in post("/api/web/login", username="locked", password="Old-12345").text
    assert post("/api/web/forgot", ticket=d["ticket"], code=_code(), password="New-12345").json() == {"username": "locked"}
    assert post("/api/web/login", username="locked", password="New-12345").json()["token"]
    assert accounts._fails_tg[555]                                                  # nobody else's
    accounts.forget_wrong_tries("locked", "3.9.9.9", 555)
    assert accounts.login(555, "locked", "New-12345") == "locked"
    _reset()


def check_codes():
    for k in ("RESEND_API_KEY", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"):
        os.environ.pop(k, None)
    assert signup.options() == {"google": False, "email": False}
    _fails(signup.email_start, "a@b.com", "1.1.1.1", text="isn't available")
    _fails(signup.google_start, "1.1.1.1", text="isn't available")
    os.environ.update(RESEND_API_KEY="re_test", GOOGLE_CLIENT_ID="cid", GOOGLE_CLIENT_SECRET="sec")
    assert signup.options() == {"google": True, "email": True}
    _fails(signup.email_start, "nope", "1.1.1.1")
    _fails(signup.email_start, "", "1.1.1.1")
    t = signup.email_start(" Someone@Example.com ", "1.1.1.1")
    assert SENT[-1]["to"] == ["someone@example.com"] and _code() in SENT[-1]["text"] and len(_code()) == 6
    good = _code()
    assert good not in json.dumps(signup._codes)                      # kept as a hash
    other = signup.email_start("other@example.com", "1.1.1.2")
    _fails(signup.email_check, other, good if good != _code() else "x")       # another ticket's code
    assert signup.email_check(t, f" {good[:3]} {good[3:]} ") == "someone@example.com"
    _fails(signup.email_check, t, good, text="expired")               # once
    t = signup.email_start("someone@example.com", "1.1.1.1")
    good, bad = _code(), "000000" if _code() != "000000" else "111111"
    for _ in range(signup.CODE_TRIES - 1):
        _fails(signup.email_check, t, bad, text="isn't right")
    _fails(signup.email_check, t, bad, text="Too many")
    _fails(signup.email_check, t, good, text="expired")
    t = signup.email_start("someone@example.com", "1.1.1.1")
    signup._codes[t]["until"] = time.time() - 1
    _fails(signup.email_check, t, _code(), text="expired")
    _fails(signup.email_start, "someone@example.com", "9.9.9.9", text="Too many")       # 3 an hour for one address
    _reset()
    for n in range(10):
        signup.email_start(f"p{n}@example.com", "1.1.1.1")
    _fails(signup.email_start, "p11@example.com", "1.1.1.1", text="Too many")          # 10 an hour for one network
    _reset()


def check_guest_moves_in():
    gid, path = _guest("5.5.5.1")
    end = subscriptions.get_status(gid)["premium_until"]
    assert end > time.time()
    out = _in("ann.lee@example.com", "email", gid, "5.5.5.1")
    name = out["username"]
    assert out["created"] and out["guest_moved"] and name == "my.ann.lee"
    s = accounts.web_session(out["token"])
    uid = s["uid"]
    assert not accounts.is_guest_id(uid) and accounts.is_data_id(uid)
    books = library.list_books(uid)
    assert [b["title"] for b in books.values()] == ["My textbook"] and flashcards.count_due(uid, next(iter(books))) == 1
    sub = subscriptions.get_status(uid)
    assert abs(sub["premium_until"] - end) < 1 and sub["promo_credits"] == config.TRIAL_CREDITS
    assert subscriptions.tier_of(uid) == "basic" and not subscriptions.library_access(uid)
    assert subscriptions.tier_of(gid) is None and promos.promo_info(uid)["kind"] == "trial"
    assert ws.webapp_api._upload_limit(uid) == config.WEB_TRIAL_MAX_UPLOAD_MB * 1024 * 1024
    # the cleanup, long after: the files stay
    promos.purge_guest_books(gid)
    promos.purge_ended_guests(time.time() + 90 * 86400)
    assert os.path.exists(path) and library.list_books(uid)
    # another browser, another guest's trial: the same account, its work joins, the trial isn't longer
    gid2, path2 = _guest("5.5.5.2")
    again = _in("ann.lee@example.com", "google", gid2, "5.5.5.2")
    assert not again["created"] and again["username"] == name and len(library.list_books(uid)) == 2 and os.path.exists(path2)
    assert abs(subscriptions.get_status(uid)["premium_until"] - end) < 1
    # after the trial: guest limits, the books are still there
    subscriptions.end_trial(uid)
    assert subscriptions.tier_of(uid) is None and len(library.list_books(uid)) == 2
    assert ws.webapp_api._access_details(uid, False, name)["kind"] == "free"
    # no guest at all, and a guest without a trial (its network had one)
    assert subscriptions.tier_of(accounts.account_data_id(_in("solo@example.com", "email", None, "5.5.5.3")["username"])) is None
    promos.WEB_TRIALS_PER_NETWORK, cap = 1, promos.WEB_TRIALS_PER_NETWORK
    gid3, _ = _guest("5.5.5.1", book=False)
    promos.WEB_TRIALS_PER_NETWORK = cap
    assert subscriptions.tier_of(gid3) is None
    n = _in("late@example.com", "email", gid3, "5.5.5.1")["username"]
    assert subscriptions.tier_of(accounts.account_data_id(n)) is None
    for i in range(signup.NEW_ACCOUNTS_PER_NETWORK):
        _in(f"many{i}@example.com", "email", None, "5.5.5.9")
    _fails(_in, "many9@example.com", "email", None, "5.5.5.9", text="Too many new accounts")
    assert not _in("many0@example.com", "email", None, "5.5.5.9")["created"]       # an old one still gets in
    _reset()


def check_existing():
    # a bought account's email was only typed at the shop: the owner of the address doesn't get in, nor does its buyer
    accounts.shop_create("buyer", "Pw-12345", "buyer@example.com", "pro", 30, "Order #9 unit 1")
    accounts.create_account("boss", "Pw-12345", "", "boss@example.com", None, "max")
    accounts._update("boss", lambda a: a.update(telegram_id=999001, signup="email"))
    for mail in ("buyer@example.com", "boss@example.com"):
        _fails(_in, mail, "email", None, "6.6.6.1", text="username and password")
    n = _in("gone@example.com", "email", None, "6.6.6.1")["username"]
    accounts.set_disabled(n, True)
    _fails(_in, "gone@example.com", "email", None, "6.6.6.1", text="disabled")
    # the admin puts another address on a free account: not proven
    n = _in("first@example.com", "email", None, "6.6.6.1")["username"]
    accounts.set_email(n, "second@example.com")
    _fails(_in, "second@example.com", "email", None, "6.6.6.1", text="username and password")
    # a failed move keeps the guest cookie, and the next sign-in brings the work
    gid, _ = _guest("6.6.6.2")
    real = signup.data_migration.merge_user_data
    signup.data_migration.merge_user_data = lambda *a: 1 / 0
    out = _in("retry@example.com", "email", gid, "6.6.6.2")
    signup.data_migration.merge_user_data = real
    uid = accounts.account_data_id(out["username"])
    assert not out["guest_moved"] and not library.list_books(uid)
    assert _in("retry@example.com", "email", gid, "6.6.6.2")["guest_moved"] and len(library.list_books(uid)) == 1
    assert subscriptions.tier_of(uid) == "basic"                 # with the rest of its trial
    # refused requests take no memory
    before = len(signup._hits)
    for i in range(50):
        signup._allowed([("full", 0, 60), (f"x{i}", 5, 60)])
    assert len(signup._hits) == before
    # the network's AI allowance also counts for free accounts
    ws.web_guest.current_ip.set("6.6.6.7")
    asked = 0
    for i in range(5):
        u = accounts.account_data_id(_in(f"net{i}@example.com", "email", None, "6.6.6.7")["username"])
        try:
            for _ in range(3):
                subscriptions.consume(u, "questions")
                asked += 1
        except subscriptions.QuotaExceeded:
            pass
    ws.web_guest.current_ip.set(None)
    assert asked == ws.web_guest.ip_limit("questions"), asked
    _reset()


def check_buying():
    gid, _ = _guest("7.7.7.1")
    old = _in("kim@example.com", "email", gid, "7.7.7.1")
    name, uid = old["username"], accounts.account_data_id(old["username"])
    cost_ledger.record_carried(uid, 0.2, 1)
    assert subscriptions.credit_status(uid)["used"] == 20 and accounts.email_in_use("kim@example.com")
    # a new account bought with that email (typed by anyone) never opens the free one; the paid order still goes through
    accounts.shop_create("thief", "Pw-99999", "kim@example.com", "pro", 30, "Order #1 unit 1")
    thief = accounts.web_session(accounts.web_login("thief", "Pw-99999", "7.7.7.9")[0])["uid"]
    assert thief != uid and not library.list_books(thief) and accounts.account("thief")["email"] is None
    assert accounts.account(name)["access"] == "free" and accounts.web_session(old["token"])["uid"] == uid
    assert accounts.shop_create("thief", "Pw-99999", "kim@example.com", "pro", 30, "Order #1 unit 1")["again"]
    # a plan for the free account itself: everything stays, the trial's use isn't charged, Google still opens it
    assert accounts.shop_renew_problem(accounts.account(name), "max", 30) is None
    assert accounts.shop_renew(name, "max", 30, "Order #2 unit 1")["changed"]
    a = accounts.account(name)
    assert a["access"] == "full" and 29 < (a["expires_at"] - time.time()) / 86400 <= 30
    assert subscriptions.tier_of(uid) == "max" and subscriptions.library_access(uid) and len(library.list_books(uid)) == 1
    assert subscriptions.account_credit_status(name)["used"] == 0
    cost_ledger.record_carried(uid, 0.05, 2)
    assert subscriptions.account_credit_status(name)["used"] == 5
    assert not accounts.shop_renew(name, "max", 30, "Order #2 unit 1")["changed"]
    gid2, path2 = _guest("7.7.7.5")
    assert _in("kim@example.com", "google", gid2, "7.7.7.1")["username"] == name
    promos.purge_ended_guests(time.time() + 90 * 86400)
    assert len(library.list_books(uid)) == 2 and os.path.exists(path2)           # a guest's work joins a paid one too
    # the admin gives one days
    n = _in("gift@example.com", "email", None, "7.7.7.4")["username"]
    accounts.set_access(n, 10)
    assert subscriptions.tier_of(accounts.account_data_id(n)) == "basic"
    _reset()


def _google(**claims):
    key, url = signup.google_start("8.8.8.1")
    q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
    assert q["redirect_uri"].endswith("/api/web/google/callback") and q["scope"] == "openid email" and "sec" != q.get("client_secret")
    CLAIMS.clear()
    CLAIMS.update({"aud": "cid", "iss": "https://accounts.google.com", "exp": time.time() + 600, "nonce": q["nonce"],
                   "email": "G.User@gmail.com", "email_verified": True, **claims})
    return key, q["state"]


def check_google():
    key, state = _google()
    signup.google_callback(key, state, "c1")
    form = TOKEN_FORMS[-1]
    assert form["code"] == "c1" and form["client_secret"] == "sec" and len(form["code_verifier"]) > 40
    assert signup.google_finish(key) == "g.user@gmail.com"
    _fails(signup.google_finish, key, text="expired")
    key, state = _google()
    _fails(signup.google_finish, key)                                             # before Google answered
    key, state = _google()
    _fails(signup.google_callback, "another-browser", state, "c")
    _fails(signup.google_callback, None, state, "c")
    _fails(signup.google_callback, key, "wrong", "c")
    _fails(signup.google_callback, key, state, "c")                              # used up by the wrong try
    for bad in ({"aud": "other"}, {"iss": "https://evil.example"}, {"nonce": "x"}, {"nonce": None}, {"exp": time.time() - 5},
                {"email_verified": False}, {"email_verified": "true"}, {"email": None}, {"email": "nope"}):
        key, state = _google(**bad)
        _fails(signup.google_callback, key, state, "c")
        _fails(signup.google_finish, key)
    _reset()


def _shot(page, name):
    if SHOTS:
        page.wait_for_timeout(250)
        page.screenshot(path=os.path.join(SHOTS, f"signup-{name}.png"))


def check_browser(base, url):
    from playwright.sync_api import sync_playwright
    os.environ["WEB_ORIGIN"] = base
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=ws._chromium())
        ctx, page, errors = ws._new_page(browser)
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(url)                                                          # a guest, its trial starts
        page.wait_for_selector(".app-dialog-msg")
        page.click(".trial-welcome button[data-v='1']")
        ws._wait_for(page, "!document.getElementById('splash')")
        page.wait_for_selector("#save-work")
        _shot(page, "banner")
        page.click("#save-work")
        page.wait_for_selector("#signin-google")
        _shot(page, "sheet")
        page.fill("#signin-email", "browser.mail@example.com")
        page.click("#signin-send")
        page.wait_for_selector("#signin-code")
        code = _code()
        page.fill("#signin-code", "000000" if code != "000000" else "111111")
        page.click("#signin-go")
        page.wait_for_selector("#signin-error:not([hidden])")
        _shot(page, "code")
        page.fill("#signin-code", code)
        page.click("#signin-go")
        page.wait_for_selector("#signin-login-box:not([hidden])")
        assert page.is_hidden("#login-user") and page.is_hidden("#login-guest") and page.is_hidden("#signin-send")
        _shot(page, "choose")
        page.fill("#signin-user", "own1")
        page.click("#signin-create")
        assert "8 characters" in page.inner_text("#signin-error")
        page.fill("#signin-pass", "Pw-12345")
        page.click("#signin-create")
        ws._wait_for(page, "document.getElementById('signin-error').textContent.includes('already exists')")
        page.fill("#signin-user", "browser.mail")
        page.click("#signin-create")
        ws._wait_for(page, "me && me.username === 'browser.mail' && me.promo && me.promo.kind === 'trial'")
        assert page.is_hidden("#save-work") and page.is_visible("#promo-banner") and page.is_hidden("#guest-banner")
        assert not [c for c in ctx.cookies() if c["name"] == ws.web_guest.COOKIE_NAME]
        subscriptions.end_trial(accounts.account_data_id(page.evaluate("me.username")))
        page.reload()
        ws._wait_for(page, "me && me.free_account && me.tier === 'expired'")
        assert "Free account" in page.inner_text("#guest-banner")
        ws._wait_for(page, "!document.getElementById('splash')")
        page.evaluate("openLoginSheet()")
        assert "Your free account" in page.inner_text("#account-pane")
        assert "browser.mail@example.com" in page.inner_text("#me-rows")
        _shot(page, "account")
        page.click('[data-acctab="plan"]')
        assert "Free account" in page.inner_text("#account-access") and page.is_hidden("#plan-credits") and page.is_hidden("#me-rows")
        _shot(page, "plan")
        page.click("#plan-buy")
        assert page.locator("#plan-list .plan-card [data-buy-plan]").count() == 3 and page.is_hidden("#plan-buy")
        _shot(page, "plans")
        page.click("#plan-back")
        assert page.is_visible("#plan-buy")
        page.click('[data-acctab="purchases"]')
        ws._wait_for(page, "document.getElementById('purchases-list').textContent.includes('No purchases yet')")
        page.click('[data-acctab="support"]')
        page.wait_for_selector('#support-ways a[href^="https://t.me/"]')
        _shot(page, "support")
        page.click('[data-acctab="me"]')
        # another username, then another email (two codes), then a new password: this page stays signed in
        page.click('[data-change="username"]')
        page.fill("#me-new", "own1")
        page.click("#me-go")
        ws._wait_for(page, "document.getElementById('me-error').textContent.includes('already exists')")
        page.fill("#me-new", "browser.two")
        _shot(page, "change")
        page.click("#me-go")
        page.wait_for_selector("#me-code")
        page.fill("#me-code", _code())
        _shot(page, "change-code")
        page.click("#me-go")
        ws._wait_for(page, "document.getElementById('me-note').textContent.includes('username was changed')")
        assert "browser.two" in page.inner_text("#me-rows") and "browser.two" in page.inner_text("#account-title")
        page.click('[data-change="email"]')
        page.fill("#me-new", "second.mail@example.com")
        page.click("#me-go")
        page.wait_for_selector("#me-code")
        page.fill("#me-code", _code())
        page.click("#me-go")
        ws._wait_for(page, "document.getElementById('me-change-hint').textContent.includes('confirm the new address')")
        assert SENT[-1]["to"] == ["second.mail@example.com"] and page.input_value("#me-code") == ""
        page.fill("#me-code", _code())
        page.click("#me-go")
        ws._wait_for(page, "document.getElementById('me-rows').textContent.includes('second.mail@example.com')")
        page.click('[data-change="password"]')
        assert page.is_hidden("#me-new")
        page.click("#me-go")
        page.wait_for_selector("#me-pass")
        page.fill("#me-code", _code())
        page.fill("#me-pass", "Changed-1")
        _shot(page, "change-password")
        page.click("#me-go")
        ws._wait_for(page, "document.getElementById('me-note').textContent.includes('password was changed')")
        page.reload()
        ws._wait_for(page, "typeof me !== 'undefined' && me && me.username === 'browser.two'")
        # a running plan: what is left, credits, renewing; a lower plan waits
        accounts.set_access("browser.two", 30)
        accounts.set_tier("browser.two", "pro")
        page.reload()
        ws._wait_for(page, "typeof me !== 'undefined' && me && me.plan.tier === 'pro' && !me.free_account")
        ws._wait_for(page, "!document.getElementById('splash')")
        page.evaluate("openLoginSheet()")
        page.click('[data-acctab="plan"]')
        assert page.is_visible("#plan-credits") and page.is_visible(".credit-meter") and "Renew or upgrade" in page.inner_text("#plan-buy")
        _shot(page, "plan-running")
        page.click("#plan-buy")
        text = page.inner_text("#plan-list")
        assert "Renew Pro" in text and "Upgrade to Max" in text and "once your Pro plan ends" in text, text
        page.evaluate("document.querySelector('#plan-list [data-buy-plan=max]').scrollIntoView()")
        _shot(page, "plans-running")
        _reset()
        assert not errors, errors
        ctx.close()
        # forgot password, from the login screen
        ctx, page, errors = ws._new_page(browser)
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(url + "?login=1")
        ws._wait_for(page, "!document.getElementById('splash')")
        page.fill("#login-user", "browser.two")
        page.fill("#login-pass", "forgotten")
        page.click("#login-go")
        page.wait_for_selector("#login-error:not([hidden])")
        _shot(page, "wrong")
        page.click("#login-forgot")
        assert page.input_value("#forgot-who") == "browser.two" and page.is_hidden("#login-user") and page.is_hidden("#login-guest")
        _shot(page, "forgot")
        page.click("#forgot-back")
        assert page.is_visible("#login-user") and page.is_hidden("#forgot-box")
        page.click("#login-forgot")
        page.fill("#forgot-who", "nobody.here")
        page.click("#forgot-send")
        ws._wait_for(page, "document.getElementById('forgot-error').textContent.includes('No account')")
        page.fill("#forgot-who", "second.mail@example.com")
        page.click("#forgot-send")
        page.wait_for_selector("#forgot-code")
        page.fill("#forgot-code", _code())
        page.fill("#forgot-pass", "Brand-new-1")
        _shot(page, "newpass")
        page.click("#forgot-save")
        ws._wait_for(page, "typeof me !== 'undefined' && me && me.username === 'browser.two'")
        assert not errors, errors
        ctx.close()
        # Google, from the login screen: cancelled, then done
        ctx, page, errors = ws._new_page(browser)
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(url + "?login=1")
        page.wait_for_selector("#signin-google")
        ws._wait_for(page, "!document.getElementById('splash')")
        _shot(page, "login")
        ANSWER["cancel"] = True
        page.click("#signin-google")
        ws._wait_for(page, "document.getElementById('signin-error').textContent.includes('cancelled')")
        assert "google_error" not in page.url and "login" not in page.url, page.url       # a reload starts clean
        ANSWER["cancel"] = False
        page.click("#signin-google")
        page.wait_for_selector("#signin-login-box:not([hidden])")
        assert "is confirmed" in page.inner_text("#signin-login-note") and page.is_hidden("#login-user")
        page.fill("#signin-user", "browser.google")
        page.fill("#signin-pass", "Pw-12345")
        page.press("#signin-pass", "Enter")
        ws._wait_for(page, "typeof me !== 'undefined' && me && me.username === 'browser.google'")
        assert "google" not in page.url and not errors, (page.url, errors)
        browser.close()


def main():
    promos.WEB_TRIALS_PER_DAY = 50
    ws.web_guest.IDS_PER_IP_PER_DAY = 20
    stub = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
    threading.Thread(target=stub.serve_forever, daemon=True).start()
    os.environ["RESEND_API_URL"] = f"http://127.0.0.1:{stub.server_port}/emails"
    signup.GOOGLE_AUTH = f"http://127.0.0.1:{stub.server_port}/auth"
    os.environ["GOOGLE_TOKEN_URL"] = f"http://127.0.0.1:{stub.server_port}/token"
    server, url = ws._serve()
    try:
        check_codes()
        check_choosing()
        check_forgot()
        check_changes()
        check_forgot_unlocks(url.replace("/webapp/", ""))
        check_guest_moves_in()
        check_existing()
        check_buying()
        check_google()
        check_browser(url.replace("/webapp/", ""), url)
    finally:
        server.should_exit = True
        shutil.rmtree(ws._tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
    print("SIGNUP OK")
