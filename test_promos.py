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
    assert m["plan"]["credits"]["monthly"] == TRIAL_CREDITS and m["plan"]["features"]["export"] is False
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
    assert len(texts) == 1 and texts[0].startswith("🎁 Your bonus with your iMD subscription is on")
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
        subscriptions.require_feature(401, "export")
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
    shutil.rmtree(_tmp, ignore_errors=True)
    print("PROMOS OK")


if __name__ == "__main__":
    main()
