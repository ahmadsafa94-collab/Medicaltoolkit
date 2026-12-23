"""
The owner's admin panel (its Toolkit tab) on the accounts: /api/panel/accounts... with PANEL_TOOLKIT_KEY. Nothing without
the key, every action of the app's Users screen with it, also while the Telegram lock is on, and no way round it for the
app's own admin routes. Run: python test_panel_accounts.py  (prints "PANEL ACCOUNTS OK").
"""
import os
import shutil
import tempfile

_tmp = tempfile.mkdtemp(prefix="tk-panel-")
os.environ["STORAGE_DIR"] = _tmp
KEY = "panel-toolkit-key-0123456789"
os.environ.pop("PANEL_TOOLKIT_KEY", None)
for _name in ("TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY", "VOYAGE_API_KEY"):
    os.environ.setdefault(_name, "123:abc")

from starlette.applications import Starlette  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import accounts  # noqa: E402
import panel_link  # noqa: E402
import webapp_api  # noqa: E402


def main() -> None:
    app = Starlette(routes=[r for r in webapp_api.routes if getattr(r, "path", "").startswith(("/api/panel/accounts", "/api/admin/accounts"))],
                    exception_handlers={webapp_api.HTTPException: webapp_api._api_error_handler})
    client = TestClient(app, raise_server_exceptions=False)
    base = "/api/panel/accounts"
    new = {"username": "Ann.Lee", "password": None, "email": "ann@mail.com", "note": "n", "tier": "pro", "days": 30, "extra_credits": 100}

    # not set up, then a wrong or missing key: nothing happens
    assert client.get(base, headers={"X-Api-Key": KEY}).status_code == 404
    os.environ["PANEL_TOOLKIT_KEY"] = KEY
    if not panel_link.panel_key():     # read at import
        raise AssertionError("panel_key() doesn't see PANEL_TOOLKIT_KEY")
    for headers in ({}, {"X-Api-Key": "nope"}, {"X-Shop-Key": KEY}):
        assert client.get(base, headers=headers).status_code == 401
        assert client.post(base, json=new, headers=headers).status_code == 401
    assert accounts.account("ann.lee") is None

    key = {"X-Api-Key": KEY}
    # the key opens only the panel's own routes
    assert client.get("/api/admin/accounts", headers=key).status_code in (401, 403)
    assert client.post("/api/admin/accounts", json=new, headers=key).status_code in (401, 403)

    r = client.post(base, json=new, headers=key)
    assert r.status_code == 200 and r.json()["username"] == "ann.lee" and len(r.json()["password"]) >= 8, r.text
    assert r.headers["cache-control"] == "no-store"
    assert client.post(base, json=new, headers=key).status_code == 400            # taken
    data = client.get(base, headers=key).json()
    a = data["accounts"][0]
    assert a["username"] == "ann.lee" and "password" not in a and "user_ids" not in a and a["credits"]["extra"] == 100, a
    assert [p["tier"] for p in data["plans"]] and all("prices_usd" in p for p in data["plans"]) and data["credit_packs"]

    def act(action, body=None):
        r = client.post(f"{base}/ann.lee/{action}", json=body or {}, headers=key)
        assert r.status_code == 200, (action, r.text)
        return r.json()

    end = accounts.account("ann.lee")["expires_at"]
    act("access", {"mode": "extend", "days": 10})
    assert abs(accounts.account("ann.lee")["expires_at"] - end - 10 * 86400) < 2
    act("tier", {"tier": "max"})
    act("credits", {"credits": 50})
    act("email", {"email": "new@mail.com"})
    assert act("password", {"password": None})["password"]
    act("unlink")
    act("disable", {"disabled": True})
    a = accounts.account("ann.lee")
    assert a["tier"] == "max" and a["email"] == "new@mail.com" and a["disabled"], a

    one = client.get(f"{base}/ann.lee", headers=key).json()
    assert one["account"]["tier"] == "max" and "password" not in one["account"] and "costs" in one and one["credits"]["extra"] == 150, one
    assert client.get(f"{base}/ghost", headers=key).status_code == 404

    # with the panel's Telegram lock on, the panel itself still works
    real, panel_link.locked_now = panel_link.locked_now, lambda: True
    act("disable", {"disabled": False})
    panel_link.locked_now = real
    act("delete")
    assert accounts.account("ann.lee") is None

    # too many wrong keys from one place
    codes = [client.get(base, headers={"X-Api-Key": "x"}).status_code for _ in range(25)]
    assert codes[-1] == 429 and client.get(base, headers=key).status_code == 200
    print("PANEL ACCOUNTS OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(_tmp, ignore_errors=True)
