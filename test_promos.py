"""
🎁 Free Basic days and 📊 the funnel (promos.py, funnel.py; owner, 17 Dec 2026). Run: python test_promos.py
(prints "PROMOS OK").

The trial: once per person, only for someone who never paid, never a downgrade, never for a website guest or an
account; its start, reminder and end messages (the end with the plans and the buy button); a bought plan replaces it;
its credits are TRIAL_CREDITS. The iMD bonus: idempotent per key, kept for an unknown customer until their first visit,
added to Basic days, skipped on Pro/Max, on an account (linked or by email, also waiting for a later account), the
shop endpoint. The funnel's numbers and the panel's breakdown.
"""
import asyncio
import hashlib
import hmac
import json
import os
import shutil
import sys
import tempfile
import time
from urllib.parse import urlencode

_tmp = tempfile.mkdtemp(prefix="tk-promos-")
os.environ["STORAGE_DIR"] = _tmp
os.environ["SHOP_API_KEY"] = "shopkey"
os.environ["ADMIN_USER_IDS"] = "1"
os.environ["TELEGRAM_BOT_TOKEN"] = "123456:TESTTOKEN"
for _name in ("ANTHROPIC_API_KEY", "VOYAGE_API_KEY"):
    os.environ.setdefault(_name, "x")

from starlette.testclient import TestClient  # noqa: E402

import accounts  # noqa: E402
import funnel  # noqa: E402
import panel_link  # noqa: E402
import promos  # noqa: E402
import subscriptions  # noqa: E402
import webapp_api  # noqa: E402
from config import IMD_GIFT_CREDITS, TRIAL_CREDITS  # noqa: E402

DAY = 86400


def init_data(uid: int) -> str:
    fields = {"auth_date": str(int(time.time())), "user": json.dumps({"id": uid, "first_name": "T"})}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", b"123456:TESTTOKEN", hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text, kw))


def known(uid):
    subscriptions.touch_user(uid)


def main() -> None:
    client = TestClient(webapp_api.app, raise_server_exceptions=False)
    sent = []

    async def fake_send(chat_id, texts):
        sent.extend((chat_id, t) for t in texts)
    webapp_api._send_texts = fake_send

    def me(uid):
        return client.get("/api/me", headers={"X-Telegram-Init-Data": init_data(uid)}).json()

    # --- 1. the trial: first use, once, Basic limits, messages --------------------------------------------------------
    m = me(101)
    assert m["tier"] == "premium" and m["plan"]["tier"] == "basic" and m["plan"]["shelf_limit"] == 5, m["plan"]
    assert m["promo"]["kind"] == "trial" and m["promo"]["days_left"] == 3, m.get("promo")
    assert m["plan"]["credits"]["monthly"] == TRIAL_CREDITS and m["plan"]["features"] == {"multi_book": False}
    assert len(sent) == 1 and sent[0][0] == 101 and sent[0][1].startswith("🎁 You have 3 days of Medical Toolkit Basic free:")
    sub = subscriptions.get_status(101)
    assert sub["premium_source"] == "trial" and abs(sub["premium_until"] - time.time() - 3 * DAY) < 60
    assert subscriptions.get_bot_stats()["premium_users"] == 0          # free days aren't paying users
    # once only: a later visit (another day, the cache cleared) and after the end give nothing more
    promos._seen_today.clear()
    me(101)
    assert len(sent) == 1
    s = subscriptions.get_status(101)
    s["premium_until"] = time.time() - 10
    subscriptions._save(101, s)
    promos._seen_today.clear()
    m = me(101)
    assert m["tier"] == "guest" and m.get("promo") is None and len(sent) == 1
    assert promos.start_trial(101) is None

    # --- 2. never for someone who paid, a website guest, an account; never a downgrade ----------------------------------
    subscriptions.grant_premium(102, 30, source="admin", tier="pro")
    assert promos.on_visit(102) == [] and subscriptions.tier_of(102) == "pro"
    s = subscriptions.get_status(102)
    s["premium_until"] = time.time() - 5                           # a lapsed paid plan: paid once, no trial
    subscriptions._save(102, s)
    assert promos.on_visit(102, force=True) == [] and subscriptions.tier_of(102) is None
    assert promos.on_visit(accounts.GUEST_ID_BASE + 5) == [] and promos.on_visit(accounts.WEB_ID_BASE + 3) == []
    assert promos.on_visit(1) == []                                # the admin
    accounts.create_account("paid.one", "Pw-12345", "", None, 30, "basic")
    accounts.login(103, "paid.one", "Pw-12345")
    assert promos.on_visit(103) == [] and subscriptions.get_status(103)["trial"]["by"] == "account"
    accounts.logout(103)
    assert promos.on_visit(103, force=True) == [] and subscriptions.tier_of(103) is None   # used an account: no trial

    # a paid plan bought during the trial replaces it (shop buyer_id) and the trial credits never stick to it
    assert promos.on_visit(104) and subscriptions.tier_of(104) == "basic"
    r = client.post("/api/shop/account", headers={"X-Shop-Key": "shopkey"},
                    json={"username": "buyer.104", "password": "Pw-12345", "email": "b104@example.com", "tier": "pro",
                          "days": 30, "note": "Order #1 unit 1", "buyer_id": 104})
    assert r.status_code == 200, r.text
    assert subscriptions.tier_of(104) is None and subscriptions.get_status(104)["premium_until"] is None
    # an admin grant during a trial: full credits, the trial's days dropped
    assert promos.on_visit(105)
    subscriptions.grant_premium(105, 30, source="admin", tier="basic")
    s = subscriptions.get_status(105)
    assert s["premium_source"] == "admin" and "promo_credits" not in s and abs(s["premium_until"] - time.time() - 30 * DAY) < 60
    assert subscriptions.credit_status(105)["monthly"] == 150

    # --- 3. reminder and end messages ----------------------------------------------------------------------------------
    bot = FakeBot()
    assert promos.on_visit(106)
    until = subscriptions.get_status(106)["premium_until"]
    assert asyncio.run(promos.send_due(bot, now=time.time())) == 1       # 101's ended trial (section 1)
    assert [c for c, *_ in bot.sent] == [101]
    assert asyncio.run(promos.send_due(bot, now=until - DAY + 60)) == 1
    assert bot.sent[-1][0] == 106 and bot.sent[-1][1].startswith("⏳ Your free Medical Toolkit Basic ends in about a day")
    assert asyncio.run(promos.send_due(bot, now=until - 7200)) == 0        # the reminder only once
    s = subscriptions.get_status(106)
    s["premium_until"] = time.time() - 1
    subscriptions._save(106, s)
    assert asyncio.run(promos.send_due(bot)) == 1
    chat, text, kw = bot.sent[-1]
    assert chat == 106 and text.startswith("Your 3 free days of Medical Toolkit Basic have ended") and "*Plans*" in text
    assert kw["parse_mode"] == "Markdown" and kw["reply_markup"].inline_keyboard[0][0].url.endswith("MedicAccounts_bot")
    assert asyncio.run(promos.send_due(bot)) == 0                            # the end message only once
    # someone whose trial was replaced by a plan gets no end message
    promos.on_visit(107)
    promos.bought(107)
    assert asyncio.run(promos.send_due(bot, now=time.time() + 10 * DAY)) == 0

    # --- 4. the iMD 1-year bonus ------------------------------------------------------------------------------------------
    key = {"X-Shop-Key": "shopkey"}
    gift = lambda body: client.post("/api/shop/imd_gift", headers=key, json=body)
    assert client.post("/api/shop/imd_gift", json={"key": "k", "telegram_id": 5}).status_code in (401, 403)
    assert gift({"key": "x"}).status_code == 400
    assert gift({"key": "x", "telegram_id": 5, "days": 16}).status_code == 400          # never more than 15 days
    # an admin's id (or an email the Toolkit can't use): answered "skipped", so the shop doesn't retry it forever
    r = gift({"key": "imd-admin", "telegram_id": 1}).json()
    assert r["status"] == "skipped" and subscriptions.get_status(1).get("premium_source") is None, r
    assert gift({"key": "imd-admin", "telegram_id": 1}).json()["again"] is True
    assert promos._mask("dr.house@example.com") == "d***@example.com"
    # a customer the Toolkit never saw: kept, applied at the first visit (with its message), counts as the trial
    r = gift({"key": "imd-unit-1", "telegram_id": 201}).json()
    assert r["status"] == "pending" and subscriptions.tier_of(201) is None
    assert gift({"key": "imd-unit-1", "telegram_id": 201}).json()["again"] is True
    texts = promos.on_visit(201)
    assert len(texts) == 1 and texts[0].startswith("🎁 Your bonus with your Medic Accounts subscription is on")
    s = subscriptions.get_status(201)
    assert s["premium_source"] == "imd_gift" and abs(s["premium_until"] - time.time() - 15 * DAY) < 60
    assert subscriptions.credit_status(201)["monthly"] == IMD_GIFT_CREDITS
    assert promos.start_trial(201) is None
    # known, on the trial: 15 days more, once per key (a retry or "deliver again" adds nothing)
    promos.on_visit(202)
    t_end = subscriptions.get_status(202)["premium_until"]
    for _ in range(2):
        assert gift({"key": "imd-unit-2", "telegram_id": 202}).status_code == 200
    s = subscriptions.get_status(202)
    assert abs(s["premium_until"] - t_end - 15 * DAY) < 5 and s["promo_credits"] == TRIAL_CREDITS + IMD_GIFT_CREDITS
    assert gift({"key": "imd-unit-3", "telegram_id": 202}).json()["status"] == "applied"   # another unit: 15 more
    assert abs(subscriptions.get_status(202)["premium_until"] - t_end - 30 * DAY) < 5
    # a paid Basic: 15 more days, its full credits kept; Pro / Max: nothing at a lower tier
    known(203)
    subscriptions.grant_premium(203, 30, source="admin", tier="basic")
    end = subscriptions.get_status(203)["premium_until"]
    assert gift({"key": "imd-unit-4", "telegram_id": 203}).json()["status"] == "applied"
    s = subscriptions.get_status(203)
    assert abs(s["premium_until"] - end - 15 * DAY) < 5 and s["premium_source"] == "admin"
    assert subscriptions.credit_status(203)["monthly"] == 150
    known(204)
    subscriptions.grant_premium(204, 30, source="admin", tier="max")
    end = subscriptions.get_status(204)["premium_until"]
    r = gift({"key": "imd-unit-5", "telegram_id": 204}).json()
    assert r["status"] == "skipped" and subscriptions.get_status(204)["premium_until"] == end
    assert subscriptions.tier_of(204) == "max"
    # a linked account: Basic gets 15 days; a running Pro account gets nothing
    accounts.create_account("basic.acct", "Pw-12345", "", "ba@example.com", 30, "basic")
    accounts.login(205, "basic.acct", "Pw-12345")
    end = accounts.account("basic.acct")["expires_at"]
    assert gift({"key": "imd-unit-6", "telegram_id": 205}).json()["status"] == "applied"
    assert abs(accounts.account("basic.acct")["expires_at"] - end - 15 * DAY) < 5
    accounts.create_account("pro.acct", "Pw-12345", "", "pa@example.com", 30, "pro")
    accounts.login(206, "pro.acct", "Pw-12345")
    end = accounts.account("pro.acct")["expires_at"]
    assert gift({"key": "imd-unit-7", "telegram_id": 206}).json()["status"] == "skipped"
    assert accounts.account("pro.acct")["expires_at"] == end and accounts.account("pro.acct")["tier"] == "pro"
    # a website-only customer (no Telegram id): by the account's email; none yet -> waits for that account
    assert gift({"key": "imd-unit-8", "email": "BA@example.com"}).json()["status"] == "applied"
    assert abs(accounts.account("basic.acct")["expires_at"] - end) > 29 * DAY      # 15 + 15 on basic.acct
    assert gift({"key": "imd-unit-9", "email": "new@example.com"}).json()["status"] == "pending"
    r = client.post("/api/shop/account", headers=key, json={"username": "new.acct", "password": "Pw-12345",
                    "email": "new@example.com", "tier": "basic", "days": 30, "note": "Order #2 unit 2"})
    assert r.status_code == 200
    assert abs(accounts.account("new.acct")["expires_at"] - time.time() - 45 * DAY) < 60
    assert promos._load()["gifts"]["imd-unit-9"]["state"] == "applied"
    # (owner, 18 Dec 2026) with the shop's password: a website customer with no account gets a Basic one for 15 days,
    # named from the email; the same key again answers the same username (the shop sends the same login again)
    r = gift({"key": "web-unit-1", "email": "Dr.Who+x@Example.com", "password": "Gift-pass-1"}).json()
    assert r["status"] == "applied" and r["new_account"] is True and r["username"] == "dr.whox", r
    a = accounts.account("dr.whox")
    assert a["email"] == "dr.who+x@example.com" and a["tier"] == "basic" and abs(a["expires_at"] - time.time() - 15 * DAY) < 60
    assert accounts.web_login("dr.whox", "Gift-pass-1", "1.2.3.4", "test")[0]
    r2 = gift({"key": "web-unit-1", "email": "dr.who+x@example.com", "password": "Gift-pass-1"}).json()
    assert r2["again"] and r2["username"] == "dr.whox" and r2["new_account"] is True
    # a second unit for the same email: 15 days more on that account, not a new account
    r3 = gift({"key": "web-unit-2", "email": "dr.who+x@example.com", "password": "Other-pass-9"}).json()
    assert r3["status"] == "applied" and r3["username"] == "dr.whox" and r3["new_account"] is False
    assert abs(accounts.account("dr.whox")["expires_at"] - time.time() - 30 * DAY) < 60
    # a taken name gets a number; a bonus that waited (before accounts were made) is made now when the password comes
    accounts.create_account("sam", "Pw-12345", "", None, 30, "basic")
    assert gift({"key": "web-unit-3", "email": "sam@example.org"}).json()["status"] == "pending"
    r4 = gift({"key": "web-unit-3", "email": "sam@example.org", "password": "Gift-pass-3"}).json()
    assert r4["status"] == "applied" and r4["username"] == "sam2" and r4["new_account"] and not r4["again"], r4
    assert "sam@example.org" not in promos._load()["pending_email"]
    assert gift({"key": "web-unit-4", "email": "z@example.org", "password": "short"}).status_code == 400
    # a crash after the account was made but before the bonus was saved: the shop's retry gets the same new account,
    # with its password, and no second 15 days
    promos._save, _real_save = (lambda d: None), promos._save
    r5 = None
    try:
        promos.grant_imd_gift("web-unit-5", None, "crash@example.org", 15, "Crash-pass-5")
    except KeyError:
        pass   # the "crash": the account was made, the bonus not saved
    finally:
        promos._save = _real_save
    data = promos._load(); data["gifts"]["web-unit-5"] = {"tg": None, "email": "crash@example.org", "days": 15, "state": "pending", "at": time.time()}
    promos._save(data)
    r5 = gift({"key": "web-unit-5", "email": "crash@example.org", "password": "Crash-pass-5"}).json()
    assert r5["status"] == "applied" and r5["new_account"] is True and r5["username"] == "crash", r5
    assert abs(accounts.account("crash")["expires_at"] - time.time() - 15 * DAY) < 60
    assert accounts.web_login("crash", "Crash-pass-5", "1.2.3.4", "test")[0]

    # --- 5. the funnel -----------------------------------------------------------------------------------------------------
    shutil.rmtree(os.path.join(_tmp, "_admin", "funnel.db"), ignore_errors=True)
    os.remove(os.path.join(_tmp, "_admin", "funnel.db"))
    funnel._READY["path"] = ""
    now = time.time()
    for uid in (301, 302, 303, 304):
        funnel.record(uid, "started", now)
    funnel.record(301, "started", now + 50)                       # only the first time counts
    for uid in (301, 302, 303):
        funnel.record(uid, "feature")
    for uid in (301, 302):
        funnel.record(uid, "limit")
    funnel.record(301, "plans")
    funnel.record(301, "bought")
    funnel.record(301, "trial", now)
    funnel.record(302, "trial", now)
    funnel.record(303, "imd_gift", now)
    funnel.record(1, "started")                                  # the admin isn't counted
    funnel.record(399, "started", now - 10 * DAY)                # started before the range
    t = funnel.table(now - 3600, now + 3600)
    rows = {r[0]: r[1:] for r in t["rows"]}
    assert rows["1. Started"] == [4, 100] and rows["2. Tried a feature"] == [3, 75.0]
    assert rows["3. Hit a limit"] == [2, 50.0] and rows["4. Saw plans"] == [1, 25.0] and rows["5. Bought"] == [1, 25.0]
    assert rows["Free trial: started"] == [2, 50.0] and rows["Free trial → bought (% of free trial people)"] == [1, 50.0]
    assert rows["iMD bonus: started"] == [1, 25.0] and rows["iMD bonus → bought (% of imd bonus people)"] == [0, 0]
    assert t["cols"] == ["Step", "Users", "% of started"]
    # the real hooks: a guest's limit and an AI use
    subscriptions.consume(401, "questions")
    subscriptions.check(402, "questions")
    try:
        subscriptions.require_feature(401, "multi_book")
    except subscriptions.FeatureNotInPlan:
        pass
    got = {(w, k) for w, k, _ in __import__("sqlite3").connect(funnel._path()).execute("SELECT * FROM events")}
    assert ("401", "feature") in got and ("401", "limit") in got and ("402", "feature") not in got
    # the panel's breakdown
    today = time.strftime("%Y-%m-%d", time.gmtime())
    subscriptions.set_stats_start(now - 2 * DAY)
    from datetime import date
    out = panel_link.stats_range(date.fromisoformat(today), date.fromisoformat(today))
    f = out["breakdowns"]["tk_funnel"]
    assert f["cols"] == ["Step", "Users", "% of started"] and f["rows"][0][0] == "1. Started" and f["rows"][0][1] >= 4
    assert any(n.startswith("Funnel: counted only from") for n in out["notes"])
    web_trial(client)
    shutil.rmtree(_tmp, ignore_errors=True)
    print("PROMOS OK")


def web_trial(client) -> None:
    """--- 6. the website: a guest's trial, once per guest and per network ---------------------------------------------"""
    import sqlite3
    import web_guest
    G = {"X-Web-Guest": "1"}
    sent = []

    async def fake_send(chat_id, texts):
        sent.extend((chat_id, t) for t in texts)
    webapp_api._send_texts = fake_send

    def guest(ip):
        c = TestClient(webapp_api.app, base_url="https://testserver", raise_server_exceptions=False,
                       headers={"X-Real-IP": ip})
        assert c.post("/api/web/guest", headers=G).status_code == 200
        return c, web_guest.read_cookie(c.cookies.get(web_guest.COOKIE_NAME))

    def trials():
        return {int(w) for (w,) in sqlite3.connect(funnel._path()).execute("SELECT who FROM events WHERE kind='trial'")
                if accounts.is_guest_id(int(w))}

    # a new guest: 3 days of Basic (5 books, TRIAL_CREDITS), the start text once, the banner, the funnel
    c1, g1 = guest("203.0.113.10")
    m = c1.get("/api/me", headers=G).json()
    assert m["tier"] == "premium" and m["web_guest"] is True and m["full_access"] is True, m
    assert m["plan"]["tier"] == "basic" and m["plan"]["shelf_limit"] == 5 and m["plan"]["credits"]["monthly"] == TRIAL_CREDITS
    assert m["promo"]["kind"] == "trial" and m["promo"]["days_left"] == 3
    assert m["promo_message"].startswith("🎁 You have 3 days of Medical Toolkit Basic free, until ") and "menu button" not in m["promo_message"]
    assert "promo_ended" not in m and sent == []                     # nothing is sent to a chat
    assert "promo_message" not in c1.get("/api/me", headers=G).json()  # the start text only once
    assert trials() == {g1} and promos.on_visit(g1) == []           # the Telegram path never touches a guest id
    assert str(g1) not in promos._load()["watch"]                    # no chat messages for a guest

    # several trials per network (owner, 25 Dec 2026), counted for good; an entry from before then counts as one
    cap = promos.WEB_TRIALS_PER_NETWORK
    assert cap == 5 < web_guest.IDS_PER_IP_PER_DAY       # the cap on new visitors leaves room for a network's trials
    ids = [guest("192.0.2.10") for _ in range(6)]
    assert [c.get("/api/me", headers=G).json()["tier"] for c, _ in ids] == ["premium"] * 5 + ["guest"]
    last, gid_last = ids[-1]
    assert subscriptions.get_status(gid_last)["trial"]["refused"] == "network"
    assert last.get("/api/me", headers=G).json()["tier"] == "guest"                      # asked again: still full
    data = promos._load()
    key = promos._net_key("192.0.2.10")
    assert data["nets"][key]["n"] == 5
    data["nets"][key] = {"at": 1, "by": "web"}; promos._save(data)                       # the old form of an entry
    m = last.get("/api/me", headers=G).json()                                            # refused before, room now
    assert m["tier"] == "premium" and m["promo_message"] and promos._load()["nets"][key]["n"] == 2, m["tier"]
    assert subscriptions.get_status(gid_last)["trial"]["web"] is True and not subscriptions.get_status(gid_last)["trial"].get("refused")
    subscriptions.end_trial(gid_last)
    assert promos.start_web_trial(gid_last, "192.0.2.10") is None                        # one trial per visitor all the same
    assert last.get("/api/me", headers=G).json()["trial_ended"] is True
    promos.WEB_TRIALS_PER_NETWORK = 1      # the rest: what happens at a network that had all of its trials

    # cleared cookies on the same network: a new guest id, but no second trial
    c2, g2 = guest("203.0.113.10")
    assert g2 != g1
    m = c2.get("/api/me", headers=G).json()
    assert m["tier"] == "guest" and m.get("promo") is None and "promo_message" not in m and m["guest"]
    assert subscriptions.get_status(g2)["trial"]["refused"] == "network" and promos.start_web_trial(g2, "203.0.113.10") is None
    # IPv6: the same /64 is the same network; another /64 isn't
    c3, g3 = guest("2001:db8:1:1::5")
    assert c3.get("/api/me", headers=G).json()["tier"] == "premium"
    c4, g4 = guest("2001:db8:1:1::99")
    assert c4.get("/api/me", headers=G).json()["tier"] == "guest"
    c5, g5 = guest("2001:db8:1:2::5")
    assert c5.get("/api/me", headers=G).json()["tier"] == "premium"

    # a Telegram trial started in the Mini App counts for its network: no website trial on top of it there
    r = client.get("/api/me", headers={"X-Telegram-Init-Data": init_data(601), "X-Real-IP": "198.51.100.9"}).json()
    assert r["promo"]["kind"] == "trial"
    c6, g6 = guest("198.51.100.9")
    assert c6.get("/api/me", headers=G).json()["tier"] == "guest"
    # ... a paying Telegram user's visit doesn't use up a network
    known(602)
    subscriptions.grant_premium(602, 30, source="admin", tier="basic")
    client.get("/api/me", headers={"X-Telegram-Init-Data": init_data(602), "X-Real-IP": "198.51.100.77"})
    c7, g7 = guest("198.51.100.77")
    assert c7.get("/api/me", headers=G).json()["tier"] == "premium"

    # one trial per network for good: a year on, a new guest there still gets none
    data = promos._load()
    for v in data["nets"].values():
        v["at"] -= 365 * DAY
    promos._save(data)
    c8, g8 = guest("203.0.113.10")
    assert c8.get("/api/me", headers=G).json()["tier"] == "guest"
    c8b, g8b = guest("203.0.113.11")
    assert c8b.get("/api/me", headers=G).json()["tier"] == "premium"
    assert c2.get("/api/me", headers=G).json()["tier"] == "guest"

    # the daily cap: over it, no trial now (not marked: a later visit may get it)
    promos.WEB_TRIALS_PER_DAY = promos._load()["web_day"]["n"]
    c9, g9 = guest("192.0.2.50")
    assert c9.get("/api/me", headers=G).json()["tier"] == "guest" and not subscriptions.get_status(g9).get("trial")
    promos.WEB_TRIALS_PER_DAY = 100
    assert c9.get("/api/me", headers=G).json()["tier"] == "premium"

    # never over a paid plan (nothing is lowered or changed), never twice for one id
    gp = accounts.GUEST_ID_BASE + 77
    subscriptions.grant_premium(gp, 30, source="admin", tier="pro")
    before = dict(subscriptions.get_status(gp))
    assert promos.start_web_trial(gp, "192.0.2.99") is None and subscriptions.get_status(gp)["premium_tier"] == "pro"
    assert subscriptions.get_status(gp)["premium_until"] == before["premium_until"]
    assert promos.start_web_trial(g1, "192.0.2.98") is None
    assert promos.start_web_trial(601, "192.0.2.97") is None          # a Telegram id is never a website guest

    # uploads on the trial: at most WEB_TRIAL_MAX_UPLOAD_MB a book, checked by the server (start and assembled file)
    import library
    import shared_library
    from config import WEB_TRIAL_MAX_UPLOAD_MB
    from paths import user_dir
    MB = 1024 * 1024
    assert c1.get("/api/books", headers=G).json()["max_upload_mb"] == WEB_TRIAL_MAX_UPLOAD_MB == 100
    r = c1.post("/api/uploads", headers=G, json={"size": 101 * MB, "filename": "big.pdf"})
    assert r.status_code == 413 and "100MB" in r.json()["detail"], r.text
    r = c1.post("/api/uploads", headers=G, json={"size": 2 * MB, "filename": "small.pdf"})
    assert r.status_code == 200, r.text
    assert c1.delete(f"/api/uploads/{r.json()['upload_id']}", headers=G).status_code in (200, 204)
    big = os.path.join(_tmp, "assembled.part")
    with open(big, "wb") as f:
        f.truncate(101 * MB)
    up = {"path": big, "size": 2 * MB, "started": time.time(), "chunks": 1, "target": "shelf", "filename": "x.pdf", "title": "x"}
    try:
        asyncio.run(webapp_api._accept_upload({"id": g1}, up))
        raise AssertionError("an over-size assembled file was accepted")
    except webapp_api.ApiError as e:
        assert e.status_code == 413
    assert not os.path.exists(big)
    known(603)                                                         # everyone else keeps the normal cap
    assert webapp_api._upload_limit(603) == webapp_api.MAX_SHELF_UPLOAD_BYTES

    def own_book(gid, name):
        folder = os.path.join(user_dir(gid), "library")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name)
        with open(path, "wb") as f:
            f.write(b"%PDF-1")
        return library.add_book(gid, name, path, 10), path
    os.makedirs(shared_library.BOOKS_DIR, exist_ok=True)
    shared_pdf = os.path.join(shared_library.BOOKS_DIR, "Shared.pdf")
    with open(shared_pdf, "wb") as f:
        f.write(b"%PDF-1")

    def add_shared(gid):
        reg = library._load(gid)
        reg["sharedbook1"] = {"title": "Shared", "pdf_path": shared_pdf, "page_count": 10, "source": "shared"}
        library._save(gid, reg)
    b1, p1 = own_book(g1, "Mine.pdf")
    add_shared(g1)
    assert promos.purge_guest_books(g1) == 0 and os.path.exists(p1)    # never while the trial runs

    # the end: guest limits again, and the end text once (the app shows it with the plans and the buy link)
    s = subscriptions.get_status(g1)
    s["premium_until"] = time.time() - 5
    subscriptions._save(g1, s)
    m = c1.get("/api/me", headers=G).json()
    assert m["tier"] == "guest" and m.get("promo") is None and not webapp_api.has_full_access(g1)
    assert m["promo_ended"].startswith("Your 3 free days of Medical Toolkit Basic have ended") and "choose a plan" in m["promo_ended"]
    assert m["promo_ended"].endswith("Books you uploaded during the trial have been removed.")
    # its own book went (file, shelf entry, folder); the specialty book and its reference are untouched
    assert not os.path.exists(p1) and b1 not in library.list_books(g1)
    assert os.path.exists(shared_pdf) and "sharedbook1" in library.list_books(g1)
    assert promos.purge_guest_books(g1) == 0 and os.path.exists(shared_pdf)    # again: nothing more, no error
    assert m["plans"] and m["shop_url"].startswith("https://")
    assert "promo_ended" not in c1.get("/api/me", headers=G).json()   # only once
    assert promos.start_web_trial(g1, "192.0.2.96") is None
    assert all(not accounts.is_guest_id(int(k)) for k in promos._load()["watch"])

    # logging in to a paid account: the account replaces the trial; the funnel's "bought"; its uploads are kept
    b3, p3 = own_book(g3, "Kept.pdf")
    accounts.create_account("web.buyer", "Pw-12345", "", None, 30, "pro")
    r = c3.post("/api/web/login", json={"username": "web.buyer", "password": "Pw-12345"})
    assert r.status_code == 200, r.text
    assert subscriptions.tier_of(g3) is None and subscriptions.get_status(g3)["premium_until"] is None
    assert os.path.exists(p3) and b3 in library.list_books(g3) and subscriptions.get_status(g3)["trial"]["keep"] == "bought"
    assert promos.purge_ended_guests(time.time() + 10 * DAY) >= 0 and os.path.exists(p3)   # the cleanup keeps them too
    tok = r.json()["token"]
    m = c3.get("/api/me", headers={"Authorization": f"Bearer {tok}"}).json()
    assert m["tier"] == "account" and m["plan"]["tier"] == "pro" and m.get("promo") is None
    got = {(int(w), k) for w, k, _ in sqlite3.connect(funnel._path()).execute("SELECT * FROM events")}
    assert (g3, "bought") in got and (g1, "started") in got and (g2, "started") in got

    # leaving without buying (a login to an ended account): the trial ends and its uploads go at once
    b5, p5 = own_book(g5, "Gone.pdf")
    accounts.create_account("old.acct", "Pw-12345", "", None, 30, "basic")
    a = accounts._load()
    a["old.acct"]["expires_at"] = time.time() - 10
    accounts._save(a)
    r = c5.post("/api/web/login", json={"username": "old.acct", "password": "Pw-12345"})
    assert r.status_code == 200, r.text
    assert subscriptions.tier_of(g5) is None and not os.path.exists(p5) and b5 not in library.list_books(g5)
    # the hourly cleanup: a guest whose trial ended over a day ago and whose books are still there (never came back)
    b7, p7 = own_book(g7, "Left.pdf")
    s = subscriptions.get_status(g7)
    s["premium_until"] = time.time() - 5
    subscriptions._save(g7, s)
    assert promos.purge_ended_guests(time.time() + 3 * DAY + 3600) >= 0 and os.path.exists(p7)   # ended < a day ago
    assert promos.purge_ended_guests(time.time() + 4 * DAY + 60) >= 1 and not os.path.exists(p7)
    assert os.path.exists(shared_pdf) and os.path.isdir(os.path.join(_tmp, str(g7)))
    assert promos.purge_ended_guests(time.time() + 41 * DAY) >= 1 and not os.path.isdir(os.path.join(_tmp, str(g7)))
    assert os.path.exists(p3)                                                   # the buyer's, still

    # the funnel: one "trial" per website trial that started
    assert trials() == {g1, g3, g5, g7, g8b, g9} | {g for _, g in ids}, trials()
    t = funnel.table(time.time() - 3600, time.time() + 3600)
    rows = {r[0]: r[1:] for r in t["rows"]}
    assert rows["Free trial: started"][0] >= 6


if __name__ == "__main__":
    main()
