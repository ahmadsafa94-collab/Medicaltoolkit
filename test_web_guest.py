"""
Guest mode on the website (web_guest.py): "Continue as guest" gives an
anonymous guest id in a signed cookie, with exactly the guest tier and limits;
the allowance is also counted per client address, so clearing cookies doesn't
give more free AI; a guest can't reach an account's or the admin's data;
logging in from guest mode replaces the guest; and every plan-limit error
carries a machine-readable "limit" code for the app's plans sheet.
Run: python test_web_guest.py  (prints "WEB GUEST OK"), or with pytest.
"""
import hashlib
import hmac
import json
import os
import shutil
import tempfile
import time
from urllib.parse import urlencode

_tmp = tempfile.mkdtemp(prefix="tk-webguest-")
ADMIN = 999001
os.environ["STORAGE_DIR"] = _tmp
os.environ["ADMIN_USER_IDS"] = str(ADMIN)
os.environ.pop("BOOKS_BUCKET", None)
for _name in ("TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY", "VOYAGE_API_KEY"):
    os.environ.setdefault(_name, "123:abc")
from cryptography.fernet import Fernet  # noqa: E402

os.environ.setdefault("BACKUP_KEY", Fernet.generate_key().decode())

from starlette.applications import Starlette  # noqa: E402
from starlette.responses import JSONResponse  # noqa: E402
from starlette.routing import Route  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import accounts  # noqa: E402
import library  # noqa: E402
import subscriptions  # noqa: E402
import web_guest  # noqa: E402
import webapp_api  # noqa: E402
from config import TELEGRAM_BOT_TOKEN  # noqa: E402

GUEST_HDR = {"X-Web-Guest": "1"}


def init_data(tg_id: int) -> str:
    pairs = {"auth_date": str(int(time.time())), "user": json.dumps({"id": tg_id, "first_name": "T"})}
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", TELEGRAM_BOT_TOKEN.encode(), hashlib.sha256).digest()
    pairs["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(pairs)


async def _ask(request):
    """Test route: one AI question, metered and refused the way the real Ask endpoints do it."""
    user = webapp_api.require_user(request)
    try:
        with subscriptions.metered(user["id"], "questions"):
            pass
    except subscriptions.QuotaExceeded as e:
        raise webapp_api.ApiError(status_code=429, detail=str(e))
    return JSONResponse({"id": user["id"]})


def _app():
    app = Starlette(routes=list(webapp_api.routes) + [Route("/api/t/ask", _ask, methods=["POST"])],
                    exception_handlers={webapp_api.HTTPException: webapp_api._api_error_handler})
    return app


def _client(ip: str) -> TestClient:
    # https: the guest cookie is Secure. X-Real-IP: the address the hosting proxy saw.
    return TestClient(_app(), base_url="https://testserver", raise_server_exceptions=False,
                      headers={"X-Real-IP": ip})


def _start_guest(c: TestClient) -> int:
    assert c.post("/api/web/guest").status_code == 400                # a cross-site form: no app header
    r = c.post("/api/web/guest", headers=GUEST_HDR)
    assert r.status_code == 200, r.text
    raw = r.headers.get("set-cookie", "")
    low = raw.lower()
    assert "httponly" in low and "secure" in low and "samesite=strict" in low and "path=/api" in low, raw
    gid = web_guest.read_cookie(c.cookies.get(web_guest.COOKIE_NAME))
    assert gid is not None and accounts.is_guest_id(gid)
    return gid


def test_web_guest():
    import promos
    promos.WEB_TRIALS_PER_DAY = 0   # 🎁 the guest tier itself here; the website trial is tested in test_promos.py
    c = _client("203.0.113.7")

    # 1. A web guest gets an id from a cookie and the guest tier, with the same limits as a Telegram guest.
    assert c.get("/api/me").status_code == 401                         # no sign-in at all
    assert c.get("/api/me", headers=GUEST_HDR).status_code == 401      # the header without a guest cookie
    gid = _start_guest(c)
    assert _start_guest(c) == gid                                      # a valid cookie is kept, not replaced
    assert gid >= accounts.WEB_ID_BASE and accounts.is_data_id(gid)    # never a Telegram id: never messaged
    assert accounts.chat_id_for(gid) is None and accounts.username_for(gid) is None
    me = c.get("/api/me", headers=GUEST_HDR).json()
    import promos
    promos._mark_trial(5001, {"refused": "test"})   # 🎁 a Telegram guest whose free trial is over (the comparison below)
    tg_me = c.get("/api/me", headers={"X-Telegram-Init-Data": init_data(5001)}).json()
    assert me["tier"] == "guest" and me["web_guest"] is True and me["full_access"] is False and me["username"] is None
    assert me["guest"] == tg_me["guest"] and me["plan"]["limits"] == tg_me["plan"]["limits"]
    assert me["plans"] and me["shop_url"].startswith("https://")
    pub = _client("192.0.2.1").get("/api/plans").json()    # the plans sheet before anyone is signed in
    assert pub["plans"] == me["plans"] and pub["shop_url"] == me["shop_url"]
    assert c.get("/api/me").status_code == 401   # the cookie alone (no X-Web-Guest header, e.g. another site) isn't a sign-in

    # Account ids never land in the guest block, and a signed cookie for a non-guest id is refused.
    assert not accounts.is_guest_id(accounts.WEB_ID_BASE + 1) and not accounts.is_guest_id(5001)
    assert web_guest.read_cookie(web_guest.make_cookie(accounts.WEB_ID_BASE + 1)) is None
    assert web_guest.read_cookie(web_guest.make_cookie(ADMIN)) is None
    assert web_guest.read_cookie(web_guest.make_cookie(gid, now=time.time() - web_guest.COOKIE_MAX_AGE - 5)) is None
    forged = web_guest.make_cookie(gid)[:-1] + ("0" if web_guest.make_cookie(gid)[-1] != "0" else "1")
    assert web_guest.read_cookie(forged) is None

    # 2. Guest limits on the web: 3 questions a day, then 429 with the limit code (and the message kept).
    per_day = me["guest"]["questions_per_day"]
    for _ in range(per_day):
        assert c.post("/api/t/ask", headers=GUEST_HDR).status_code == 200
    r = c.post("/api/t/ask", headers=GUEST_HDR)
    assert r.status_code == 429 and r.json()["limit"] == "quota" and r.json()["limit_feature"] == "questions", r.text
    assert "guest" in r.json()["detail"]
    # Notes are free (24 Dec 2026), but only on one's own books: another account's isn't there.
    acct, pw = accounts.create_account("dr.web", "Pw-12345", tier="pro", days=30)
    did = accounts.account_data_id(acct)
    folder = os.path.join(_tmp, str(did), "library")
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "Harrison.pdf"), "wb") as f:
        f.write(b"%PDF-1")
    book = library.add_book(did, "Harrison", os.path.join(folder, "Harrison.pdf"), 10)
    r = c.post(f"/api/books/{book}/notes", json={"text": "x"}, headers=GUEST_HDR)
    assert r.status_code == 404, r.text

    # 3. A guest can't reach an account's data or the admin's endpoints.
    assert c.get("/api/books", headers=GUEST_HDR).json()["books"] == []
    assert c.get(f"/api/books/{book}/notes", headers=GUEST_HDR).status_code == 404
    assert c.get("/api/admin/accounts", headers=GUEST_HDR).status_code == 403
    assert c.post("/api/account/login", json={"username": acct, "password": pw}, headers=GUEST_HDR).status_code == 400

    # 4. Clearing cookies: a new guest id on the same address gets no more free questions today...
    web_guest.IDS_PER_IP_PER_DAY = 10   # (the cap on new ids is checked on its own below)
    c.cookies.clear()
    gid2 = _start_guest(c)
    assert gid2 != gid
    used = per_day
    while used < per_day * web_guest.IP_FACTOR:
        if c.post("/api/t/ask", headers=GUEST_HDR).status_code != 200:
            c.cookies.clear()
            _start_guest(c)
            continue
        used += 1
    c.cookies.clear()
    _start_guest(c)                      # a fresh guest id, nothing used on it yet...
    r = c.post("/api/t/ask", headers=GUEST_HDR)
    assert r.status_code == 429 and r.json()["limit"] == "network", r.text
    # ...and new guest ids for that address stop at the daily cap (429 with its code).
    web_guest.IDS_PER_IP_PER_DAY = 3
    c.cookies.clear()
    r = c.post("/api/web/guest", headers=GUEST_HDR)
    assert r.status_code == 429 and r.json()["limit"] == "guest_sessions", r.text
    # Another address still can (a guest elsewhere isn't affected), and the spoofable left of X-Forwarded-For
    # doesn't make a new address.
    other = _client("198.51.100.9")
    _start_guest(other)
    assert other.post("/api/t/ask", headers=GUEST_HDR).status_code == 200
    spoof = TestClient(_app(), base_url="https://testserver", raise_server_exceptions=False,
                       headers={"X-Forwarded-For": "1.2.3.4, 203.0.113.7"})
    assert spoof.post("/api/web/guest", headers=GUEST_HDR).status_code == 429
    # A Telegram guest (counted by Telegram id) is untouched by the address count.
    assert c.post("/api/t/ask", headers={"X-Telegram-Init-Data": init_data(5002)}).status_code == 200

    # 5. Logging in from guest mode: the guest cookie is dropped, the account's session works; logging out of a
    #    guest visit drops the cookie too.
    lc = _client("192.0.2.44")
    _start_guest(lc)
    r = lc.post("/api/web/login", json={"username": acct, "password": pw})
    assert r.status_code == 200, r.text
    assert web_guest.COOKIE_NAME not in lc.cookies
    token = r.json()["token"]
    me2 = lc.get("/api/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert me2["username"] == acct and me2["tier"] == "account" and me2["web_guest"] is False
    assert lc.get("/api/me", headers=GUEST_HDR).status_code == 401
    _start_guest(lc)
    assert lc.post("/api/account/logout", headers=GUEST_HDR).status_code == 200
    assert web_guest.COOKIE_NAME not in lc.cookies

    # 6. Limit codes for the other plan limits: a plan's feature (several books at once) and a paid plan's used-up credits.
    err = None
    try:
        try:
            subscriptions.require_feature(5003, "multi_book")
        except subscriptions.FeatureNotInPlan as e:
            raise webapp_api.ApiError(status_code=403, detail=str(e))
    except webapp_api.ApiError as e:
        err = e
    assert err is not None and webapp_api._limit_info(err) == {"limit": "feature", "limit_feature": "multi_book"}
    try:
        try:
            raise subscriptions.CreditsExhausted("pro", time.time() + 86400)
        except subscriptions.QuotaExceeded as e:
            raise webapp_api.ApiError(status_code=402, detail=str(e))
    except webapp_api.ApiError as e:
        err = e
    assert webapp_api._limit_info(err) == {"limit": "credits"}
    try:
        try:
            raise subscriptions.TooManyAtOnce()
        except subscriptions.QuotaExceeded as e:
            raise webapp_api.ApiError(status_code=429, detail=str(e))
    except webapp_api.ApiError as e:
        err = e
    assert webapp_api._limit_info(err) == {}   # not a plan limit: no plans sheet


def teardown_module(_module=None):
    shutil.rmtree(_tmp, ignore_errors=True)


if __name__ == "__main__":
    try:
        test_web_guest()
    finally:
        teardown_module()
    print("WEB GUEST OK")
