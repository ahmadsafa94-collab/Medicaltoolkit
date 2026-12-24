"""
The launch check's smaller fixes (7 Dec 2026): no extra credit month near a
plan's end; at most MAX_PARALLEL_ACTIONS AI actions at once in the chat too;
a long book stops being read when the credits run out; no AI without a plan
or credits on indexing, case turns and the book check; specialty-library
PDFs not for guests; one person can't lock a customer out of their account.
Run: python test_small_fixes.py  (prints "SMALL FIXES OK").
"""
import asyncio
import calendar
import os
import shutil
import tempfile
import time

_tmp = tempfile.mkdtemp(prefix="tk-small-")
os.environ["STORAGE_DIR"] = _tmp
for _name in ("TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY", "VOYAGE_API_KEY"):
    os.environ.setdefault(_name, "123:abc")

from starlette.applications import Starlette  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import accounts  # noqa: E402
import cost_ledger  # noqa: E402
import pdf_processor  # noqa: E402
import subscriptions  # noqa: E402
import webapp_api  # noqa: E402

D = 86400


def T(y, m, d, h=0):
    return float(calendar.timegm((y, m, d, h, 0, 0)))


def credit_months():
    def count(anchor, days):
        end = anchor + days * D
        starts, t = set(), anchor
        while t < end:
            starts.add(subscriptions._plan_month(anchor, end, t)[0])
            t += 3600
        return len(starts), subscriptions._plan_month(anchor, end, end - 3600)[2]

    for anchor, days, want in ((T(2026, 11, 7, 10), 30, 1), (T(2027, 2, 15, 9), 30, 1), (T(2027, 4, 15, 9), 30, 1),
                               (T(2027, 1, 15, 9), 90, 3), (T(2027, 1, 31, 9), 90, 3), (T(2026, 1, 15, 9), 365, 12)):
        n, refills = count(anchor, days)
        assert n == want and refills is False, (anchor, days, n, refills)
    a = T(2027, 1, 15, 9)
    assert subscriptions._plan_month(a, a + 90 * D, a + 5 * D)[2] is True
    # the texts: no refill date past the plan's end
    status = {"percent": 100, "remaining": 0, "total": 150, "extra": 0, "questions_left": 0, "monthly": 150,
              "resets_at": a + 31 * D, "refills": False, "plan_ends_at": a + 30 * D}
    text = "\n".join(subscriptions.credit_bar_text(status))
    assert "No refill before your plan ends" in text and "Refills to" not in text, text
    assert "plan ends before" in str(subscriptions.CreditsExhausted("basic", a, refills=False))


def parallel_actions():
    class Event:
        def __init__(self, uid):
            self.from_user = type("U", (), {"id": uid})()
            self.text = "x"
            self.told = []

        async def answer(self, text, **kw):
            self.told.append(text)

    gate = asyncio.Event()

    @subscriptions.ai_action
    async def handler(event):
        await gate.wait()
        return "done"

    async def run():
        events = [Event(555) for _ in range(subscriptions.MAX_PARALLEL_ACTIONS + 1)]
        tasks = [asyncio.create_task(handler(e)) for e in events]
        await asyncio.sleep(0.05)
        gate.set()
        results = await asyncio.gather(*tasks)
        assert results.count("done") == subscriptions.MAX_PARALLEL_ACTIONS and results.count(None) == 1, results
        assert sum(1 for e in events if e.told) == 1
        assert subscriptions._running.get(555, 0) == 0          # every action released
        assert await handler(Event(555)) == "done"

    asyncio.run(run())


def long_book_stops():
    accounts.create_account("reader", "Pw-12345", "", "r@mail.com", 30, "basic")
    accounts.login(777, "reader", "Pw-12345")
    calls = []
    uid = accounts.data_uid(777)          # the account's own id: what the bot charges and counts
    pdf_processor._detect_window = lambda previews, start, end, total: (
        calls.append(start), cost_ledger.current_user.get() and _spend(uid, 5.0))[0] or []
    token = cost_ledger.current_user.set(uid)
    try:
        previews = ["some medical text on this page " * 3] * 3500
        try:
            pdf_processor.detect_chapters(previews)
            raise AssertionError("should have stopped")
        except pdf_processor.ChapterDetectionError as e:
            assert "credits" in str(e), e
    finally:
        cost_ledger.current_user.reset(token)
    assert calls == [0], calls      # one window read, then stopped: the credits were gone


def _spend(user_id, usd):
    today = cost_ledger.day_key(time.time())
    with cost_ledger._day_lock:
        cost_ledger._ensure_days()
        days = cost_ledger._day_totals.setdefault(user_id, {})
        days[today] = days.get(today, 0.0) + usd


def web_gates():
    app = Starlette(routes=webapp_api.routes,
                    exception_handlers={webapp_api.HTTPException: webapp_api._api_error_handler})
    client = TestClient(app, raise_server_exceptions=False)
    accounts.create_account("paid.one", "Pw-12345", "", "p@mail.com", 30, "pro")
    accounts.create_account("ended.one", "Pw-12345", "", "e@mail.com", 30, "pro")
    accounts._update("ended.one", lambda a: a.__setitem__("expires_at", time.time() - D))
    tok_paid = accounts.web_login("paid.one", "Pw-12345", "1.1.1.1")[0]
    tok_ended = accounts.web_login("ended.one", "Pw-12345", "1.1.1.2")[0]
    h = lambda t: {"Authorization": f"Bearer {t}"}
    # a cover colour that isn't text is refused, not a server error
    real, webapp_api._book_or_404 = webapp_api._book_or_404, lambda *a: {}
    try:
        for colour in (5, ["#8a5a3c"], {}, True, "red", "#8a5a3c\n"):
            assert client.post("/api/books/b1/cover", json={"color": colour}, headers=h(tok_paid)).status_code == 400, colour
    finally:
        webapp_api._book_or_404 = real
    # a specialty-library PDF: not for someone without a plan (the paying user gets past the gate to a 404)
    assert client.get("/api/books/sh1234/file", headers=h(tok_ended)).status_code == 402
    assert client.get("/api/books/sh1234/file", headers=h(tok_paid)).status_code == 404
    # indexing: a shared book's index isn't started by someone without a plan
    import library
    import shared_library
    shared_library.get_book = lambda bid: {"title": "Lib", "pdf_path": "/nope.pdf"} if bid == "sh1234" else None
    library.upsert_shared_ref = lambda uid, bid, shared: {"title": "Lib", "pdf_path": "/nope.pdf", "shared": True}
    library.is_shared_ref = lambda book: bool(book.get("shared"))
    started = []
    webapp_api._start_shared_index = lambda bid: started.append(bid) or True
    assert client.post("/api/books/sh1234/index", headers=h(tok_ended)).status_code == 402 and not started
    assert client.post("/api/books/sh1234/index", headers=h(tok_paid)).status_code == 200 and started == ["sh1234"]
    # one's own book: needs a plan with credits
    uid_ended = accounts.web_session(tok_ended)["uid"]
    uid_paid = accounts.web_session(tok_paid)["uid"]
    library.get_book = lambda uid, bid: {"title": "Mine", "pdf_path": "/nope.pdf", "page_count": 10}
    assert client.post("/api/books/bk1/index", headers=h(tok_ended)).status_code == 402
    _spend(uid_paid, 100.0)          # all its credits used
    assert client.post("/api/books/bk1/index", headers=h(tok_paid)).status_code == 402
    # case turns without a plan: only a case started today
    import case_practice
    old = {"id": "c1", "created_at": int(time.time()) - 3 * D, "messages": [], "hidden": {}}
    case_practice.load = lambda uid, cid: dict(old)

    async def turn():
        return await webapp_api._case_call(uid_ended, "c1", lambda *a: {"ok": True})
    try:
        asyncio.run(turn())
        raise AssertionError("an old case went on without a plan")
    except webapp_api.ApiError as e:
        assert e.status_code == 402, e
    old["created_at"] = int(time.time())
    assert asyncio.run(turn()) == {"ok": True}


def lockout():
    accounts.create_account("owner.x", "Pw-12345", "", "o@mail.com", 30, "basic")
    accounts.login(4242, "owner.x", "Pw-12345")          # the owner's own Telegram account
    accounts.logout(4242)
    accounts._update("owner.x", lambda a: a.__setitem__("telegram_id", 4242))
    # someone types wrong passwords from one Telegram account: stopped, the owner isn't
    for _ in range(12):
        try:
            accounts.login(999, "owner.x", "wrong-pass")
        except accounts.AccountError:
            pass
    assert accounts.login(4242, "owner.x", "Pw-12345") == "owner.x"
    # ... and from one address on the website: stopped there, the owner logs in from elsewhere
    for _ in range(12):
        try:
            accounts.web_login("owner.x", "wrong-pass", "6.6.6.6")
        except accounts.AccountError:
            pass
    assert accounts.web_login("owner.x", "Pw-12345", "2.2.2.2")[1] == "owner.x"
    try:
        accounts.web_login("owner.x", "Pw-12345", "6.6.6.6")
        raise AssertionError("the guessing address should be held")
    except accounts.AccountError as e:
        assert "Too many" in str(e)


def main() -> None:
    credit_months()
    parallel_actions()
    long_book_stops()
    web_gates()
    lockout()
    print("SMALL FIXES OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(_tmp, ignore_errors=True)
