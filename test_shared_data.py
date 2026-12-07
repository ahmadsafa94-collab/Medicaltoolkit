"""
One account, one set of data (accounts.data_uid, data_migration): what an
account stores is the same from the Telegram Mini App, the bot chat, the
website and from another Telegram account; guests, Telegram users without an
account and the admin are untouched; data stored the old way (under Telegram
ids) is merged once, without losing anything; credits are spent from one
allowance; messages still go to the real Telegram chat.
Run: python test_shared_data.py  (prints "SHARED DATA OK").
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
from types import SimpleNamespace
from urllib.parse import urlencode

_tmp = tempfile.mkdtemp(prefix="tk-shared-")
ADMIN = 999001
os.environ["STORAGE_DIR"] = _tmp
os.environ["ADMIN_USER_IDS"] = str(ADMIN)
os.environ["ADMIN_WEB_USERNAMES"] = "boss"
os.environ.pop("BOOKS_BUCKET", None)
for _name in ("TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY", "VOYAGE_API_KEY"):
    os.environ.setdefault(_name, "123:abc")
from cryptography.fernet import Fernet  # noqa: E402

os.environ["BACKUP_KEY"] = Fernet.generate_key().decode()

from starlette.applications import Starlette  # noqa: E402
from starlette.responses import JSONResponse  # noqa: E402
from starlette.routing import Route  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import accounts  # noqa: E402
import backups  # noqa: E402
import book_check  # noqa: E402
import book_requests  # noqa: E402
import cost_ledger  # noqa: E402
import data_migration  # noqa: E402
import flashcards  # noqa: E402
import library  # noqa: E402
import notes  # noqa: E402
import patients  # noqa: E402
import subscriptions  # noqa: E402
import user_history  # noqa: E402
import webapp_api  # noqa: E402
import bot as bot_module  # noqa: E402
import customer_flow  # noqa: E402
from config import CREDIT_USD, TELEGRAM_BOT_TOKEN, TIERS  # noqa: E402

WEB = accounts.WEB_ID_BASE


class FakeBot:
    """Stands in for the Telegram bot: records where each message would go."""

    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id=None, text="", **kw):
        self.sent.append(("message", chat_id, text))

    async def send_document(self, chat_id=None, document=None, **kw):
        self.sent.append(("document", chat_id, kw.get("caption", "")))

    def chats(self):
        return [c for _, c, _ in self.sent]


def init_data(tg_id: int, username: str | None = None) -> str:
    user = {"id": tg_id, "first_name": "T"}
    if username:
        user["username"] = username
    pairs = {"auth_date": str(int(time.time())), "user": json.dumps(user)}
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", TELEGRAM_BOT_TOKEN.encode(), hashlib.sha256).digest()
    pairs["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(pairs)


def tg(tg_id: int) -> dict:
    return {"X-Telegram-Init-Data": init_data(tg_id)}


def web(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def charge(usd: float) -> None:
    """An AI call of this cost, charged the way every real one is: to whoever the work is for."""
    cost_ledger._append({"ts": time.time(), "kind": "claude", "feature": "test",
                         "user_id": cost_ledger._who(None), "usd": usd})


async def _spend(request):
    """Test route: an AI call costing ?usd= made while serving this caller."""
    user = webapp_api.require_user(request)
    usd = float(request.query_params.get("usd", "0"))
    charge(usd)
    return JSONResponse({"id": user["id"], "tg_id": user.get("tg_id"), "charged": cost_ledger.current_user.get()})


def add_book(uid: int, title: str, name: str | None = None) -> tuple[str, str]:
    """A book on `uid`'s shelf, the way an upload leaves it: a file in their library folder and a shelf entry."""
    folder = os.path.join(_tmp, str(uid), "library")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, name or f"{title}.pdf")
    with open(path, "wb") as f:
        f.write(b"%PDF-" + title.encode())
    return library.add_book(uid, title, path, 10), path


def write_json(path: str, data) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(data, f)


def all_files() -> dict[str, bytes]:
    out = {}
    for d, _dirs, files in os.walk(_tmp):
        for fn in files:
            with open(os.path.join(d, fn), "rb") as f:
                out[os.path.relpath(os.path.join(d, fn), _tmp)] = f.read()
    return out


def main() -> None:
    fake = FakeBot()
    webapp_api.tg_bot = fake
    app = Starlette(routes=list(webapp_api.routes) + [Route("/t/spend", _spend, methods=["POST"])],
                    exception_handlers={webapp_api.HTTPException: webapp_api._api_error_handler})
    client = TestClient(app, raise_server_exceptions=False)

    def titles(headers) -> set:
        r = client.get("/api/books", headers=headers)
        assert r.status_code == 200, (r.status_code, r.text)
        return {b["title"] for b in r.json()["books"]}

    def me(headers) -> dict:
        r = client.get("/api/me", headers=headers)
        assert r.status_code == 200, (r.status_code, r.text)
        return r.json()

    def web_login(name, pw) -> str:
        r = client.post("/api/web/login", json={"username": name, "password": pw})
        assert r.status_code == 200, r.text
        return r.json()["token"]

    def tg_login(tg_id, name, pw):
        return client.post("/api/account/login", json={"username": name, "password": pw}, headers=tg(tg_id))

    # ------------------------------------------------------------------
    # 1. The resolver
    # ------------------------------------------------------------------
    T1, T2, GUEST, SUB = 5001, 5002, 5003, 5004
    name, pw = accounts.create_account("dr.one", "Pw-12345", tier="pro", days=90)
    did = accounts.account_data_id(name)
    assert did > WEB and accounts.account(name)["web_id"] == did
    assert accounts.data_uid(T1) == T1 and accounts.data_uid(GUEST) == GUEST   # nobody is logged in yet
    assert accounts.data_uid(ADMIN) == ADMIN and accounts.data_uid(did) == did
    assert accounts.chat_id_for(T1) == T1 and accounts.chat_id_for(did) is None

    assert TIERS["pro"]["devices"] == 1   # the plan that produced the bug
    subscriptions.set_language(T1, "Arabic")                # chosen as a guest, before logging in
    assert tg_login(T1, name, pw).status_code == 200
    assert subscriptions.get_status(did)["language"] == "Arabic"   # the one thing a first login carries over
    assert accounts.data_uid(T1) == did and accounts.chat_id_for(did) == T1
    assert accounts.account_user_ids(name) == [did]

    # ------------------------------------------------------------------
    # 2. Saved in the Telegram Mini App -> there on the website, and back,
    #    across the device limit's unlink and a new login
    # ------------------------------------------------------------------
    book_a, _ = add_book(accounts.data_uid(T1), "Harrison")     # what an upload in the Mini App does
    assert titles(tg(T1)) == {"Harrison"}
    r = client.post(f"/api/books/{book_a}/notes", json={"text": "from telegram", "page": 3}, headers=tg(T1))
    assert r.status_code == 200, r.text
    r = client.post("/api/patients", json={"label": "Bed 1", "age": 60, "sex": "m", "drugs": []}, headers=tg(T1))
    assert r.status_code == 200, r.text
    flashcards.add_cards(accounts.data_uid(T1), book_a, "Harrison", "Ch 1", [0], [{"front": "q1", "back": "a1"}])
    subscriptions.set_language(accounts.data_uid(T1), "Persian")    # what the language picker stores

    token = web_login(name, pw)            # devices = 1: this signs the Telegram account out
    assert accounts.account(name)["telegram_id"] is None and accounts.data_uid(T1) == T1
    assert titles(web(token)) == {"Harrison"}
    assert [n["text"] for n in client.get(f"/api/books/{book_a}/notes", headers=web(token)).json()["notes"]] == ["from telegram"]
    assert [p["label"] for p in client.get("/api/patients", headers=web(token)).json()["patients"]] == ["Bed 1"]
    assert client.get(f"/api/books/{book_a}/flashcards", headers=web(token)).json()["all_count"] == 1
    assert subscriptions.get_status(did)["language"] == "Persian" and me(web(token))["username"] == name
    assert titles(tg(T1)) == set()         # signed out in Telegram: a guest again, not the account's shelf
    assert me(tg(T1))["tier"] == "guest"

    book_b, _ = add_book(did, "Robbins")   # an upload on the website
    r = client.post(f"/api/books/{book_b}/notes", json={"text": "from website"}, headers=web(token))
    assert r.status_code == 200, r.text
    r = client.post("/api/patients", json={"label": "Bed 2", "age": 41, "sex": "f", "drugs": []}, headers=web(token))
    assert r.status_code == 200, r.text
    assert client.get("/api/books", headers=web(token)).json()["shelf_used"] == 2   # one shelf, one count

    assert tg_login(T1, name, pw).status_code == 200       # back in Telegram: signs the website out
    assert client.get("/api/books", headers=web(token)).status_code == 401
    assert titles(tg(T1)) == {"Harrison", "Robbins"}
    assert client.get("/api/books", headers=tg(T1)).json()["shelf_used"] == 2
    assert {p["label"] for p in client.get("/api/patients", headers=tg(T1)).json()["patients"]} == {"Bed 1", "Bed 2"}
    assert [n["text"] for n in client.get(f"/api/books/{book_b}/notes", headers=tg(T1)).json()["notes"]] == ["from website"]

    # ------------------------------------------------------------------
    # 3. Another Telegram account logging in to the same account
    # ------------------------------------------------------------------
    assert tg_login(T2, name, pw).status_code == 400       # in use: the first has to log out (or be unlinked)
    assert client.post("/api/account/logout", headers=tg(T1)).status_code == 200
    assert accounts.account(name)["telegram_id"] is None and titles(tg(T1)) == set()
    assert tg_login(T2, name, pw).status_code == 200
    assert accounts.account(name)["telegram_id"] == T2 and accounts.data_uid(T2) == did
    assert titles(tg(T2)) == {"Harrison", "Robbins"}
    assert {p["label"] for p in client.get("/api/patients", headers=tg(T2)).json()["patients"]} == {"Bed 1", "Bed 2"}
    assert subscriptions.get_status(accounts.data_uid(T2))["language"] == "Persian"
    # Nothing of the account is left under either Telegram id.
    for t in (T1, T2):
        assert library.list_books(t) == {} and patients.list_patients(t) == []

    # ------------------------------------------------------------------
    # 4. The bot chat uses the same id (handlers called directly)
    # ------------------------------------------------------------------
    said = []

    async def answer(text, **kw):
        said.append(f"{text} {kw}")

    def message(tg_id):
        return SimpleNamespace(from_user=SimpleNamespace(id=tg_id, username=None), answer=answer, text="/recent")

    asyncio.run(user_history.record_recent(did, "Amoxicillin"))
    asyncio.run(bot_module.cmd_recent(message(T2)))
    assert "Amoxicillin" in said[-1], said
    asyncio.run(bot_module.cmd_recent(message(T1)))        # logged out: its own (empty) history
    assert "Amoxicillin" not in said[-1], said
    asyncio.run(customer_flow._show_plan(answer, accounts.data_uid(T2)))
    assert "Pro" in said[-1], said[-1]

    # The update middleware charges AI calls to the data id and blocks by person.
    async def run_update(tg_id, usd=0.0):
        seen = {}

        async def handler(event, data):
            seen["charged"] = cost_ledger.current_user.get()
            if usd:
                charge(usd)
            return "handled"

        event = SimpleNamespace(callback_query=None, message=None)
        seen["result"] = await bot_module._block_gate(handler, event, {"event_from_user": SimpleNamespace(id=tg_id)})
        return seen

    assert asyncio.run(run_update(T2))["charged"] == did
    assert asyncio.run(run_update(GUEST))["charged"] == GUEST
    assert asyncio.run(run_update(ADMIN))["charged"] == ADMIN

    # ------------------------------------------------------------------
    # 5. Credits: both surfaces spend from one allowance, the data id's
    # ------------------------------------------------------------------
    monthly = TIERS["pro"]["monthly_credits"]
    assert subscriptions.credit_status(did)["used"] == 0
    asyncio.run(run_update(T2, usd=40 * CREDIT_USD))                     # the bot chat
    r = client.post(f"/t/spend?usd={30 * CREDIT_USD}", headers=tg(T2))   # the Mini App
    assert r.json() == {"id": did, "tg_id": T2, "charged": did}, r.json()
    token = web_login(name, pw)                                          # the website (signs Telegram out)
    r = client.post(f"/t/spend?usd={20 * CREDIT_USD}", headers=web(token))
    assert r.json() == {"id": did, "tg_id": None, "charged": did}, r.json()
    status = subscriptions.credit_status(did)
    assert abs(status["used"] - 90) < 0.2 and abs(status["remaining"] - (monthly - 90)) < 0.2, status
    assert abs(me(web(token))["plan"]["credits"]["used"] - 90) < 0.2
    assert abs(subscriptions.account_credit_status(name)["used"] - 90) < 0.2
    # What a Telegram id spends when it is NOT acting for the account is never the account's:
    r = client.post(f"/t/spend?usd={200 * CREDIT_USD}", headers=tg(T2))   # T2 is a guest again
    assert r.json()["charged"] == T2
    asyncio.run(run_update(ADMIN, usd=500 * CREDIT_USD))
    assert abs(subscriptions.credit_status(did)["used"] - 90) < 0.2
    # Daily counters are one set too (the "limits doubled" half of the bug).
    cases = TIERS["pro"]["daily_cases"]
    subscriptions.consume(did, "cases", cases - 1)          # on the website
    assert tg_login(T2, name, pw).status_code == 200
    subscriptions.consume(accounts.data_uid(T2), "cases")    # the last one, in Telegram
    try:
        subscriptions.consume(accounts.data_uid(T2), "cases")
        raise AssertionError("the daily case limit should be shared")
    except subscriptions.QuotaExceeded:
        pass

    # ------------------------------------------------------------------
    # 6. Messages go to the real Telegram chat, never to a data id
    # ------------------------------------------------------------------
    fake.sent.clear()
    r = client.post("/api/request-book", json={"url": "https://example.com/book"}, headers=tg(T2))
    assert r.status_code == 200, r.text
    assert set(fake.chats()) == {ADMIN, T2}, fake.sent
    rec = book_requests.get_request(r.json()["request_id"])
    assert rec["user_id"] == T2 and rec["data_id"] == did       # chat to answer in; shelf to deliver to
    assert book_requests.count_recent(did) == 1 and book_requests.count_recent(T2) == 1

    fake.sent.clear()
    req = SimpleNamespace(headers={})
    asyncio.run(webapp_api._deliver_file(req, {"id": did, "tg_id": T2}, b"x", "cards.pdf", "cap"))
    assert fake.sent == [("document", T2, "cap")], fake.sent
    try:    # website only: no chat -> an error, not a message to the data id
        asyncio.run(webapp_api._deliver_file(req, {"id": did, "tg_id": None, "web": True}, b"x", "cards.pdf", "cap"))
        raise AssertionError("expected an error")
    except webapp_api.HTTPException as e:
        assert e.status_code == 502
    assert len(fake.sent) == 1 and not any(accounts.is_data_id(c) for c in fake.chats())
    token = web_login(name, pw)     # website session with no Telegram account linked
    fake.sent.clear()
    r = client.post("/api/request-book", json={"url": "https://example.com/b2"}, headers=web(token))
    assert r.status_code == 200 and set(fake.chats()) == {ADMIN}, fake.sent
    assert webapp_api._chat_id({"id": did, "tg_id": did}) is None

    # ------------------------------------------------------------------
    # 7. Guests and Telegram users with their own Premium: as before
    # ------------------------------------------------------------------
    assert me(tg(GUEST))["tier"] == "guest" and titles(tg(GUEST)) == set()
    assert client.post("/api/patients", json={"label": "G", "age": 30, "sex": "m", "drugs": []}, headers=tg(GUEST)).status_code == 200
    assert os.path.exists(os.path.join(_tmp, str(GUEST), "patients.json"))
    subscriptions.grant_premium(SUB, 30, tier="basic")
    book_s, _ = add_book(SUB, "Own Premium Book")
    assert accounts.data_uid(SUB) == SUB and subscriptions._plan(SUB) == ("basic", ("sub", SUB))
    assert me(tg(SUB))["tier"] == "premium" and titles(tg(SUB)) == {"Own Premium Book"}
    r = client.post(f"/t/spend?usd={10 * CREDIT_USD}", headers=tg(SUB))
    assert r.json() == {"id": SUB, "tg_id": SUB, "charged": SUB}
    assert abs(subscriptions.credit_status(SUB)["used"] - 10) < 0.2

    # ------------------------------------------------------------------
    # 8. The admin: never mapped, rights never gained or lost
    # ------------------------------------------------------------------
    boss, boss_pw = accounts.create_account("boss", "Pw-12345", tier="max", days=30)       # in ADMIN_WEB_USERNAMES
    plain, plain_pw = accounts.create_account("plain", "Pw-12345", tier="max", days=30)    # not in it
    add_book(ADMIN, "Admin Book")
    assert tg_login(ADMIN, plain, plain_pw).status_code == 200
    assert accounts.data_uid(ADMIN) == ADMIN and me(tg(ADMIN))["is_admin"] is True
    assert titles(tg(ADMIN)) == {"Admin Book"}
    plain_token = web_login(plain, plain_pw)
    m = me(web(plain_token))
    assert m["is_admin"] is False and accounts.web_session(plain_token)["uid"] == accounts.account_data_id(plain)
    assert titles(web(plain_token)) == set()                # the admin's shelf is not the account's
    assert client.get("/api/admin/accounts", headers=web(plain_token)).status_code in (403, 404)
    assert tg_login(ADMIN, boss, boss_pw).status_code == 200
    boss_token = web_login(boss, boss_pw)
    assert accounts.web_session(boss_token)["uid"] == ADMIN and me(web(boss_token))["is_admin"] is True
    assert titles(web(boss_token)) == {"Admin Book"}
    accounts.unlink(boss)
    assert me(web(boss_token))["is_admin"] is False         # unlinked: just the account again
    for uid in (did, accounts.account_data_id(boss), accounts.account_data_id(plain), T1, T2, GUEST):
        assert not subscriptions.is_admin(uid) and not subscriptions.is_admin(accounts.data_uid(uid))
    # A blocked Telegram person stays blocked in the Mini App, whatever account they use.
    subscriptions.set_blocked(T2, True)
    assert client.get("/api/books", headers=tg(T2)).status_code == 403
    assert asyncio.run(run_update(T2))["result"] is None
    subscriptions.set_blocked(T2, False)
    assert client.get("/api/books", headers=tg(T2)).status_code == 200

    # A deleted account's data id is never given to a new account.
    gone, _ = accounts.create_account("gone", "Pw-12345", tier="basic", days=30)
    gone_id = accounts.account_data_id(gone)
    add_book(gone_id, "Old owner's book")
    accounts.delete_account(gone)
    new, _ = accounts.create_account("newer", "Pw-12345", tier="basic", days=30)
    assert accounts.account_data_id(new) != gone_id and library.list_books(accounts.account_data_id(new)) == {}

    # ------------------------------------------------------------------
    # 9. Migration of data stored the old way
    # ------------------------------------------------------------------
    L1, L2, L3, LG = 6001, 6002, 6003, 6004
    now = time.time()
    raw = accounts._load()
    hashed = accounts._hash("Pw-12345")
    old_web = WEB + 500
    # (a) logged in from Telegram L1 right now; never used the website
    raw["old.a"] = {"password": hashed, "created": now - 20 * 86400, "access_start": now - 20 * 86400,
                    "telegram_id": L1, "linked_at": now - 20 * 86400, "disabled": False, "tier": "pro",
                    "access_days": 90, "expires_at": now + 70 * 86400}
    # (b) used in Telegram (L2), then the website signed Telegram out: data on both sides
    raw["old.b"] = {"password": hashed, "created": now - 20 * 86400, "access_start": now - 20 * 86400,
                    "telegram_id": None, "web_id": old_web, "disabled": False, "tier": "pro",
                    "access_days": 90, "expires_at": now + 70 * 86400}
    # (c) and (d): Telegram L3 logged in to both at some time: whose its data is can't be known
    for n in ("old.c", "old.d"):
        raw[n] = {"password": hashed, "created": now - 5 * 86400, "telegram_id": None, "disabled": False,
                  "tier": "basic", "expires_at": now + 30 * 86400}
    # (e) the admin's Telegram account is logged in to a customer's account
    raw["old.e"] = {"password": hashed, "created": now - 5 * 86400, "telegram_id": ADMIN, "disabled": False,
                    "tier": "basic", "expires_at": now + 30 * 86400}
    # accounts.py no longer writes this state: put it on disk as the old code left it
    for a in raw.values():
        a.pop("data_merged", None) if a.get("created", now) < now - 86400 else None
    write_json(accounts._PATH, raw)
    accounts._by_telegram = None
    os.makedirs(accounts._LOG_DIR, exist_ok=True)
    for n, t in (("old.b", L2), ("old.c", L3), ("old.d", L3)):
        with open(os.path.join(accounts._LOG_DIR, f"{n}.jsonl"), "a") as f:
            f.write(json.dumps({"ts": now - 86400, "kind": "login", "telegram_id": t}) + "\n")

    # old.a: everything under L1
    a1, a1_path = add_book(L1, "A One")
    notes.add_note(L1, a1, 2, "a note")
    flashcards.add_cards(L1, a1, "A One", "Ch", [0], [{"front": "f", "back": "b"}])
    patients.put(L1, patients.clean({"label": "Pt A", "age": 50, "sex": "m", "drugs": []}))
    write_json(os.path.join(_tmp, str(L1), "ask_topics.json"),
               {"topicaaaa1": {"title": "t1", "turns": [{"q": "q", "a": "a"}], "updated": now}})
    subscriptions.set_language(L1, "Persian")
    subscriptions.grant_premium(L1, 10, tier="basic")       # L1's own Premium days: stay with L1
    asyncio.run(user_history.record_recent(L1, "Metformin"))
    cost_ledger._append({"ts": now - 3600, "kind": "claude", "feature": "x", "user_id": L1, "usd": 25 * CREDIT_USD})
    refused = os.path.join(_tmp, "refused-src.pdf")
    with open(refused, "wb") as f:
        f.write(b"%PDF-refused")
    appeal = book_check.set_aside(L1, refused, source="chat", filename="r.pdf", title="R",
                                  verdict={"pages": 3, "subject": "a novel"})
    # old.b: Telegram side under L2, website side under its web id; the same file name on both shelves
    b_tg, b_tg_path = add_book(L2, "Shared Name", "same.pdf")
    b_web, b_web_path = add_book(old_web, "Shared Name", "same.pdf")
    b_tg2, _ = add_book(L2, "Only Telegram")
    notes.add_note(L2, b_tg, 1, "tg note")
    notes.add_note(old_web, b_web, 1, "web note")
    for uid, label in ((L2, "Pt TG"), (old_web, "Pt WEB")):
        patients.put(uid, patients.clean({"label": label, "age": 50, "sex": "m", "drugs": []}))
    write_json(os.path.join(_tmp, str(L2), "ask_topics.json"),
               {"topicbbbb1": {"title": "tg", "turns": [{"q": "1", "a": "1"}], "updated": now}})
    write_json(os.path.join(_tmp, str(old_web), "ask_topics.json"),
               {"topicbbbb2": {"title": "web", "turns": [{"q": "2", "a": "2"}], "updated": now}})
    # the same specialty book opened on both sides
    for uid, extra in ((L2, {"in_library": True, "bookmark_page": 7}), (old_web, {"bookmark_page": None})):
        reg = library._load(uid)
        reg["sbshared01"] = {"title": "Specialty", "pdf_path": "/x/sb.pdf", "page_count": 5, "source": "shared",
                             "chapters": None, "chapters_status": "none", "cover_color": None, **extra}
        library._save(uid, reg)
    cost_ledger._append({"ts": now - 3600, "kind": "claude", "feature": "x", "user_id": L2, "usd": 15 * CREDIT_USD})
    cost_ledger._append({"ts": now - 3600, "kind": "claude", "feature": "x", "user_id": old_web, "usd": 5 * CREDIT_USD})
    # L3, the guest LG and the admin have data of their own
    l3_book, _ = add_book(L3, "L3 Book")
    lg_book, _ = add_book(LG, "Guest Book")
    patients.put(LG, patients.clean({"label": "Pt G", "age": 50, "sex": "m", "drugs": []}))
    admin_before = library.list_books(ADMIN)
    pdfs_before = {k: v for k, v in all_files().items() if k.endswith(".pdf")}
    guest_before = {k: v for k, v in all_files().items() if k.startswith((f"{LG}/", f"{L3}/", f"{SUB}/", f"{ADMIN}/"))}

    report = data_migration.run_startup()
    assert report["moved"] == 1 and report["accounts"] >= 5, report
    skipped = {(t, why) for t, _n, why in report["skipped"]}
    asked = "logged in before, not now: asked at its next login"
    assert (ADMIN, "admin") in skipped and (L2, asked) in skipped and (L3, asked) in skipped, report
    # Telegram accounts not logged in now keep their data until the person says so
    assert set(library.list_books(L2)) == {b_tg, b_tg2, "sbshared01"}
    assert data_migration.accept_offer(L2, "old.b") is None            # not logged in to old.b: nothing moves
    assert data_migration.offer_for(L3, "old.c")["books"] == 1
    data_migration.decline(L3, "old.c")                                 # "keep them apart": not asked again
    assert data_migration.offer_for(L3, "old.c") is None and set(library.list_books(L3)) == {l3_book}
    # L2 logs in to old.b again and says yes
    assert tg_login(L2, "old.b", "Pw-12345").status_code == 200
    assert data_migration.offer_for(L2, "old.b")["books"] == 3     # + notes, patients, topics
    assert data_migration.accept_offer(L2, "old.b")["books"] >= 2
    assert data_migration.offer_for(L2, "old.b") is None
    accounts.logout(L2)

    da, db = accounts.account_data_id("old.a"), accounts.account_data_id("old.b")
    assert db == old_web and da > WEB and da != db           # a data id that existed is kept
    # old.a
    assert accounts.data_uid(L1) == da
    assert titles(tg(L1)) == {"A One"}
    assert library.get_book(da, a1)["pdf_path"] == a1_path and os.path.exists(a1_path)   # the file didn't move
    assert [n["text"] for n in notes.list_notes(da, a1)] == ["a note"]
    assert len(flashcards.get_deck(da, a1)) == 1
    assert [p["label"] for p in patients.list_patients(da)] == ["Pt A"]
    assert client.get("/api/ask/topics", headers=tg(L1)).status_code == 200
    assert "topicaaaa1" in json.load(open(os.path.join(_tmp, str(da), "ask_topics.json")))
    assert subscriptions.get_status(da)["language"] == "Persian"
    assert subscriptions._own_premium(L1) and not os.path.exists(os.path.join(_tmp, str(L1), "library.json"))
    assert asyncio.run(user_history.get_recent(da)) == ["Metformin"]
    assert abs(subscriptions.credit_status(da)["used"] - 25) < 0.2          # this month's spend came along
    assert book_check.get(appeal["id"])["user_id"] == da
    # old.b: both sides in one place, nothing overwritten
    reg = library.list_books(db)
    assert {b_tg, b_web, b_tg2, "sbshared01"} <= set(reg)
    assert reg[b_tg]["pdf_path"] == b_tg_path and reg[b_web]["pdf_path"] == b_web_path and b_tg_path != b_web_path
    assert open(b_tg_path, "rb").read() == open(b_web_path, "rb").read() == b"%PDF-Shared Name"
    assert reg["sbshared01"]["in_library"] is True and reg["sbshared01"]["bookmark_page"] == 7
    assert [n["text"] for n in notes.list_notes(db, b_tg)] == ["tg note"]
    assert [n["text"] for n in notes.list_notes(db, b_web)] == ["web note"]
    assert {p["label"] for p in patients.list_patients(db)} == {"Pt TG", "Pt WEB"}
    topics = json.load(open(os.path.join(_tmp, str(db), "ask_topics.json")))
    assert set(topics) == {"topicbbbb1", "topicbbbb2"}
    b_token = web_login("old.b", "Pw-12345")
    assert titles(web(b_token)) == {"Shared Name", "Only Telegram", "Specialty"}
    assert client.get("/api/books", headers=web(b_token)).json()["shelf_used"] == 3
    # L2 was not linked when it spent: only the data id's own spend counts (no carry for a former id)
    assert abs(subscriptions.credit_status(db)["used"] - 5) < 0.2
    # nobody else was touched; no PDF was moved, changed or lost
    after = all_files()
    assert {k: v for k, v in after.items() if k.endswith(".pdf")} == pdfs_before
    for k, v in guest_before.items():
        assert after.get(k) == v, k
    assert library.list_books(ADMIN) == admin_before and set(library.list_books(L3)) == {l3_book}
    assert set(library.list_books(LG)) == {lg_book} and accounts.data_uid(LG) == LG
    assert library.list_books(accounts.account_data_id("old.e")) == {}       # the admin's books stayed the admin's
    # spare copies of what was merged are kept inside the old folder
    assert os.path.exists(os.path.join(_tmp, str(L1), data_migration.ARCHIVE_DIR, "library.json"))
    assert os.path.exists(os.path.join(_tmp, str(L2), data_migration.ARCHIVE_DIR, "patients.json"))

    # Run again (and again after forgetting the markers, as after a crash or a restored backup): same result.
    def state():
        skip = ("_admin/data_moves.json", "_admin/accounts.json", "_admin/users_index.json", "_admin/account_logs/",
                "_admin/web_sessions.json", "_admin/cost_log.jsonl", "_backups/")
        return {k: v for k, v in all_files().items()
                if not k.startswith(skip) and f"/{data_migration.ARCHIVE_DIR}/" not in k and "subscription.json" not in k}

    snap = state()
    ledger = open(cost_ledger._LOG_PATH).read()
    assert data_migration.run_startup() == {"accounts": 0, "moved": 0, "skipped": []}
    assert state() == snap
    raw = accounts._load()
    for a in raw.values():
        a.pop("data_merged", None)
    write_json(accounts._PATH, raw)
    accounts._by_telegram = None
    moves = json.load(open(data_migration._MOVES_PATH))
    for m in moves["moved"].values():
        m["done"] = False                                   # as if it had crashed mid-move
    write_json(data_migration._MOVES_PATH, moves)
    # ...with a half-merged leftover: the source file is back in place
    shutil.copy(os.path.join(_tmp, str(L2), data_migration.ARCHIVE_DIR, "patients.json"),
                os.path.join(_tmp, str(L2), "patients.json"))
    data_migration.run_startup()
    assert state() == snap, [(k, snap.get(k), v) for k, v in state().items() if snap.get(k) != v]
    assert open(cost_ledger._LOG_PATH).read() == ledger     # the carried spend isn't counted twice
    assert abs(subscriptions.credit_status(da)["used"] - 25) < 0.2
    assert {p["label"] for p in patients.list_patients(db)} == {"Pt TG", "Pt WEB"}
    # A Telegram id is moved once, to one account: logging in elsewhere later moves nothing.
    accounts.unlink("old.a")
    add_book(L1, "Later Guest Book")
    assert tg_login(L1, "old.c", "Pw-12345").status_code == 200
    assert data_migration.adopt(L1, "old.c") is None
    assert library.list_books(accounts.account_data_id("old.c")) == {} and len(library.list_books(L1)) == 1
    assert titles(tg(L1)) == set()
    # Logged in to an account whose plan ended: the Telegram account's own Premium still applies
    subscriptions.grant_premium(L1, 10, tier="max")
    accounts._update("old.c", lambda a: a.__setitem__("expires_at", time.time() - 60))
    assert subscriptions.tier_of(accounts.data_uid(L1)) == "max"
    # An unreadable file on the account's side is set aside (not lost) and the Telegram side is merged in
    accounts.create_account("old.f", "Pw-12345", tier="basic", days=30)
    d7, t7 = accounts.account_data_id("old.f"), 6010
    os.makedirs(os.path.join(_tmp, str(d7)), exist_ok=True)
    for fn in ("library.json", "patients.json"):
        with open(os.path.join(_tmp, str(d7), fn), "w") as f:
            f.write("{broken")
    bk7, _ = add_book(t7, "F Book")
    patients.put(t7, patients.clean({"label": "Pt F", "age": 50, "sex": "m", "drugs": []}))
    assert data_migration.adopt(t7, "old.f")
    assert set(library.list_books(d7)) == {bk7}
    assert [p["label"] for p in patients.list_patients(d7)] == ["Pt F"]
    assert sum(n.startswith(("library.json.unreadable-", "patients.json.unreadable-"))
               for n in os.listdir(os.path.join(_tmp, str(d7)))) == 2

    # ------------------------------------------------------------------
    # 10. Backups still carry everything
    # ------------------------------------------------------------------
    blob, count = backups.make_archive()
    import io
    import tarfile
    names = set(tarfile.open(fileobj=io.BytesIO(backups._fernet().decrypt(blob)), mode="r:gz").getnames())
    for want in ("_admin/accounts.json", "_admin/data_moves.json", f"{da}/library.json", f"{db}/patients.json",
                 f"{did}/notes/{book_a}.json", f"{L1}/{data_migration.ARCHIVE_DIR}/library.json"):
        assert want in names, want
    assert not any(n.endswith(".pdf") for n in names)
    os.remove(os.path.join(_tmp, str(db), "patients.json"))
    assert backups.restore_archive(blob) == count
    assert {p["label"] for p in patients.list_patients(db)} == {"Pt TG", "Pt WEB"}

    print("SHARED DATA OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(_tmp, ignore_errors=True)
