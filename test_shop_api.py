"""
The sales bot's endpoints (/api/shop/account, /check, /renew, /credits): a new
account on a plan, a plan for an existing account, a credit pack, each applied
once per order note. Run: python test_shop_api.py  (prints "SHOP API OK").
"""
import os
import shutil
import sys
import tempfile
import time

_tmp = tempfile.mkdtemp(prefix="tk-shop-")
os.environ["STORAGE_DIR"] = _tmp
os.environ["SHOP_API_KEY"] = "shopkey"
for _name in ("TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY", "VOYAGE_API_KEY"):
    os.environ.setdefault(_name, "123:abc")

from starlette.applications import Starlette  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import accounts  # noqa: E402
import subscriptions  # noqa: E402
import webapp_api  # noqa: E402


def main() -> None:
    app = Starlette(routes=[r for r in webapp_api.routes if getattr(r, "path", "").startswith("/api/shop/")],
                    exception_handlers={webapp_api.HTTPException: webapp_api._api_error_handler})
    client = TestClient(app, raise_server_exceptions=False)
    key = {"X-Shop-Key": "shopkey"}

    def post(path, body, headers=key):
        r = client.post("/api/shop/account" + path, json=body, headers=headers)
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, {}

    day = 86400
    new = {"username": "Dr.Di", "password": "Pw-12345", "email": "di@mail.com", "tier": "pro", "days": 90,
           "note": "Order #1 unit 1"}
    # the key
    assert post("", new, {"X-Shop-Key": "nope"})[0] == 403
    assert post("/renew", {}, {})[0] == 403 and post("/credits", {}, {})[0] == 403 and post("/check", {}, {})[0] == 403
    # check: free, then taken
    assert post("/check", {"username": "dr.di"})[1]["exists"] is False
    assert post("/check", {"username": "a b"})[1]["valid"] is False
    # a new account needs a plan and days
    assert post("", {**new, "tier": "gold"})[0] == 400 and post("", {**new, "days": None})[0] == 400
    assert accounts.account("dr.di") is None
    status, body = post("", new)
    assert status == 200 and body["username"] == "dr.di" and body["tier"] == "pro", (status, body)
    a = accounts.account("dr.di")
    assert a["tier"] == "pro" and abs(a["expires_at"] - (time.time() + 90 * day)) < 60 and body["expires_at"] == a["expires_at"]
    assert accounts.verify("dr.di", "Pw-12345") if hasattr(accounts, "verify") else True
    # the same order again: 200, nothing changes; another order with the same username: refused
    again = post("", new)
    assert again[0] == 200 and accounts.account("dr.di")["expires_at"] == a["expires_at"], again
    assert post("", {**new, "note": "Order #2 unit 5", "email": "other@mail.com"})[0] == 400
    chk = post("/check", {"username": "DR.DI"})[1]
    assert chk["exists"] and chk["renewable"] and chk["tier"] == "pro", chk

    # the same plan again: added after its end date; once per note
    end = a["expires_at"]
    status, body = post("/renew", {"username": "dr.di", "tier": "pro", "days": 30, "note": "Order #3 unit 7"})
    assert status == 200 and body["changed"] and abs(body["expires_at"] - (end + 30 * day)) < 1, (status, body)
    status, body = post("/renew", {"username": "dr.di", "tier": "pro", "days": 30, "note": "Order #3 unit 7"})
    assert status == 200 and not body["changed"] and abs(body["expires_at"] - (end + 30 * day)) < 1, (status, body)
    # a purchase never makes an active plan worse (anyone can type a username): Pro with 120 days left can't become
    # Basic, nor Max for 30 days (it would end sooner); Max for 180 days (ends later) starts now
    end = accounts.account("dr.di")["expires_at"]
    assert post("/renew", {"username": "dr.di", "tier": "basic", "days": 365, "note": "Order #4 unit 1"})[0] == 400
    status, body = post("/renew", {"username": "dr.di", "tier": "max", "days": 30, "note": "Order #4 unit 2"})
    assert status == 400 and "end before" in body["detail"], (status, body)
    assert accounts.account("dr.di")["tier"] == "pro" and accounts.account("dr.di")["expires_at"] == end
    chk = post("/check", {"username": "dr.di", "tier": "basic", "days": 30})[1]
    assert "lower plan" in chk["renew_problem"], chk
    assert post("/check", {"username": "dr.di", "tier": "pro", "days": 30})[1]["renew_problem"] is None
    status, body = post("/renew", {"username": "dr.di", "tier": "max", "days": 180, "note": "Order #4 unit 8"})
    assert status == 200 and body["tier"] == "max" and abs(body["expires_at"] - (time.time() + 180 * day)) < 60, (status, body)
    assert accounts.account("dr.di")["tier"] == "max"
    # an ended plan may be followed by any plan
    accounts._update("dr.di", lambda x: x.__setitem__("expires_at", time.time() - day))
    status, body = post("/renew", {"username": "dr.di", "tier": "basic", "days": 30, "note": "Order #4 unit 9"})
    assert status == 200 and body["tier"] == "basic" and abs(body["expires_at"] - (time.time() + 30 * day)) < 60, (status, body)
    accounts._update("dr.di", lambda x: x.update(tier="max", expires_at=time.time() + 180 * day))
    # one order note is applied to one account only
    post("", {**new, "username": "other.one", "email": "o@mail.com", "note": "Order #9 unit 1"})
    status, body = post("/renew", {"username": "other.one", "tier": "pro", "days": 30, "note": "Order #3 unit 7"})
    assert status == 400 and "another account" in body["detail"], (status, body)
    # the same new-account order sent again with another password: the account gets the password being delivered
    assert post("", {**new, "username": "other.one", "email": "o@mail.com", "password": "Changed-99", "note": "Order #9 unit 1"})[0] == 200
    assert accounts._check_account("Changed-99", accounts._load()["other.one"])
    assert post("/check", {"username": "x.y.z", "email": "o@mail.com"})[1]["email_taken"] is True
    assert post("", {**new, "days": "abc", "note": "z"})[0] == 400 and post("", {**new, "days": 99999, "note": "z"})[0] == 400
    # refused: unknown account, unknown plan, no days
    assert post("/renew", {"username": "nobody", "tier": "pro", "days": 30, "note": "n"})[0] in (400, 404)
    assert post("/renew", {"username": "dr.di", "tier": "gold", "days": 30, "note": "n"})[0] == 400
    assert post("/renew", {"username": "dr.di", "tier": "pro", "note": "n"})[0] == 400
    assert accounts.account("dr.di")["tier"] == "max"

    # a credit pack: once per note
    before = subscriptions.account_credit_status("dr.di")["extra"]
    status, body = post("/credits", {"username": "dr.di", "credits": 300, "note": "Order #5 unit 9"})
    assert status == 200 and body["changed"] and body["extra"] == before + 300, (status, body)
    status, body = post("/credits", {"username": "dr.di", "credits": 300, "note": "Order #5 unit 9"})
    assert status == 200 and not body["changed"] and body["extra"] == before + 300, (status, body)
    assert post("/credits", {"username": "dr.di", "credits": 100, "note": "Order #6 unit 10"})[1]["extra"] == before + 400
    assert post("/credits", {"username": "nobody", "credits": 100, "note": "x"})[0] in (400, 404)
    assert post("/credits", {"username": "dr.di", "credits": -5, "note": "y"})[0] == 400
    assert post("/credits", {"username": "dr.di", "credits": "many", "note": "y"})[0] == 400
    assert subscriptions.account_credit_status("dr.di")["extra"] == before + 400

    # four requests for one credit order at once: added once
    import threading
    before = subscriptions.account_credit_status("dr.di")["extra"]
    answers = []
    threads = [threading.Thread(target=lambda: answers.append(post("/credits", {"username": "dr.di", "credits": 100, "note": "Order #7 unit 1"})))
               for _ in range(4)]
    [t.start() for t in threads]; [t.join() for t in threads]
    assert subscriptions.account_credit_status("dr.di")["extra"] == before + 100, answers
    assert sum(1 for st, b in answers if st == 200 and b.get("changed")) == 1, answers

    # Cut off mid-order (a restart between the change and its note): the retry doesn't apply it twice
    def forget(note):
        with accounts._lock:
            accounts._set_shop_note(note, None, None)
    # credits added, the claim left "pending": a fresh claim waits; a stale one is retried without adding again
    before = subscriptions.account_credit_status("dr.di")["extra"]
    assert accounts.shop_credits_claim("dr.di", "Order #8 unit 1")
    subscriptions.add_extra_credits(50, username="dr.di", order="Order #8 unit 1")
    assert post("/credits", {"username": "dr.di", "credits": 50, "note": "Order #8 unit 1"})[1]["changed"] is False
    # ... and one cut off BEFORE adding: "being applied" (an error), not "added"; after the wait it is added
    before2 = subscriptions.account_credit_status("dr.di")["extra"]
    assert accounts.shop_credits_claim("dr.di", "Order #8 unit 4")
    status, body = post("/credits", {"username": "dr.di", "credits": 20, "note": "Order #8 unit 4"})
    assert status == 400 and "being applied" in body["detail"], (status, body)
    notes = accounts._load_shop_notes(); notes["Order #8 unit 4"]["at"] -= 600; accounts._save_shop_notes(notes)
    status, body = post("/credits", {"username": "dr.di", "credits": 20, "note": "Order #8 unit 4"})
    assert status == 200 and body["changed"] and body["extra"] == before2 + 20, (status, body)
    before += 20
    notes = accounts._load_shop_notes(); notes["Order #8 unit 1"]["at"] -= 600; accounts._save_shop_notes(notes)
    status, body = post("/credits", {"username": "dr.di", "credits": 50, "note": "Order #8 unit 1"})
    assert status == 200 and body["extra"] == before + 50, (status, body)
    assert accounts._load_shop_notes()["Order #8 unit 1"]["state"] == "done"
    # a renewal applied, its note lost: not applied again
    end = accounts.account("dr.di")["expires_at"]
    assert post("/renew", {"username": "dr.di", "tier": "max", "days": 30, "note": "Order #8 unit 2"})[1]["changed"]
    forget("Order #8 unit 2")
    status, body = post("/renew", {"username": "dr.di", "tier": "max", "days": 30, "note": "Order #8 unit 2"})
    assert status == 200 and not body["changed"] and abs(body["expires_at"] - (end + 30 * day)) < 1, (status, body)
    # a new account made, its note lost: the retry answers as before instead of "username taken"
    assert post("", {**new, "username": "late.one", "email": "late@mail.com", "note": "Order #8 unit 3"})[0] == 200
    forget("Order #8 unit 3")
    status, body = post("", {**new, "username": "late.one", "email": "late@mail.com", "note": "Order #8 unit 3"})
    assert status == 200 and body["again"], (status, body)

    # without the key variable the endpoints don't exist
    os.environ["SHOP_API_KEY"] = ""
    assert post("/check", {"username": "dr.di"})[0] == 404 and post("", new)[0] == 404
    print("SHOP API OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(_tmp, ignore_errors=True)
        sys.stdout.flush()
