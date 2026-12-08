"""
🔐 The owner's admin panel (lives on @MedicAccounts_bot, admin.medicaccounts.app; Medic-ChatBot MAP.md section G).

Two links, both with PANEL_TOOLKIT_KEY (the same value is set on the shop bot; at least 16 characters; while it is
unset nothing here does anything and GET /api/panel/stats answers 404):

  * GET /api/panel/stats?days=1|7|30 -- the panel's dashboard card (users, premium, active, new users, AI cost).
    Read-only. Days are counted in UTC (1 = since 00:00 UTC today).
  * the panel's 🔒 Lock Telegram admin switch, read from the shop (GET <PANEL_SHOP_URL>/api/panel/lock) and cached
    LOCK_CACHE_SECONDS. While it is on, the admin's Telegram admin panel (admin_flow), the appeal decisions and the
    admin endpoints of the Mini App and the website are refused with LOCK_TEXT; using the bot as a reader is not.
    (The website is included: a website admin session can be made from Telegram alone, by setting an admin account's
    password from the Telegram admin panel before the lock.) The last clear answer is kept in
    STORAGE_DIR/_admin/panel_lock.json: once "locked" was read it stays locked until the shop answers "unlocked" (also
    when its panel is switched off: 200 "panel": "off"; a 404 is no answer). Only when it was never read, or was last "unlocked", does a shop that can't be reached count as
    unlocked (security review M1, 8 Dec 2026).
"""

import asyncio
import collections
import hmac
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

LOCK_TEXT = "🔒 Admin actions from Telegram are locked — unlock in the panel."
LOCK_CACHE_SECONDS = 5
_LOCK = {"at": -1e9, "v": False}
_BAD_KEY: dict = {}


def panel_key() -> str:
    key = (os.environ.get("PANEL_TOOLKIT_KEY") or "").strip()
    return key if len(key) >= 16 else ""


def shop_url() -> str:
    return (os.environ.get("PANEL_SHOP_URL") or "https://medicaccounts.app").strip().rstrip("/")


def _state_path() -> str:
    from config import STORAGE_DIR
    return os.path.join(STORAGE_DIR, "_admin", "panel_lock.json")


def _last_known() -> bool:
    try:
        with open(_state_path()) as f:
            return json.load(f).get("locked") is True
    except (OSError, ValueError, AttributeError):
        return False


def _remember(value: bool) -> None:
    if _last_known() == value and os.path.exists(_state_path()):
        return
    try:
        os.makedirs(os.path.dirname(_state_path()), exist_ok=True)
        tmp = _state_path() + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"locked": value, "at": time.time()}, f)
        os.replace(tmp, _state_path())
    except OSError:
        logger.exception("panel: lock state not saved")


async def refresh_lock() -> bool:
    """Reads the switch from the shop (3 s). A clear answer is kept; without one, the last clear answer stands."""
    value = False
    key = panel_key()
    if key:
        import httpx
        answer = None
        try:
            async with httpx.AsyncClient(timeout=3) as http:
                r = await http.get(shop_url() + "/api/panel/lock", headers={"X-Api-Key": key})
            if r.status_code == 200 and isinstance(r.json().get("locked"), bool):
                answer = r.json()["locked"]
            # anything else (a 404 from Railway\'s edge, an old shop build, 401, 5xx) is no answer: the last one stands
        except Exception as e:
            logger.info("panel: lock state not read (%s)", type(e).__name__)
        if answer is None:
            value = _last_known()
        else:
            value = answer
            _remember(value)
    _LOCK.update(at=time.monotonic(), v=value)
    return value


async def locked() -> bool:
    if time.monotonic() - _LOCK["at"] < LOCK_CACHE_SECONDS:
        return _LOCK["v"]
    return await refresh_lock()


def locked_now() -> bool:
    """For synchronous checks: the value refresh_loop keeps fresh; before its first read, the saved last answer."""
    if _LOCK["at"] < 0:
        return bool(panel_key()) and _last_known()
    return _LOCK["v"]


async def refresh_loop() -> None:
    while panel_key():
        try:
            await refresh_lock()
        except Exception:
            logger.exception("panel: lock refresh failed")
        await asyncio.sleep(LOCK_CACHE_SECONDS)


def install_aiogram(*routers, dp=None, dp_handlers=()) -> None:
    """An inner middleware on each router: it runs only when one of that router's handlers matched, so only admin
    actions are refused (and only for an admin; customers using the same router, e.g. Appeal, are untouched). On the
    dispatcher itself only the admin handlers registered there (dp_handlers: the ⚙️ Admin button, specialty-library
    and book-delivery uploads, /restore) are gated (security review M2)."""
    import subscriptions
    admin_callbacks = set(dp_handlers)

    async def gate(handler, event, data):
        user = getattr(event, "from_user", None)
        if user is None or not subscriptions.is_admin(user.id) or not await locked():
            return await handler(event, data)
        return await _refuse(event)

    async def dp_gate(handler, event, data):
        h = data.get("handler")
        if getattr(h, "callback", None) not in admin_callbacks:
            return await handler(event, data)
        return await gate(handler, event, data)

    async def _refuse(event):
        try:
            from aiogram.types import CallbackQuery
            if isinstance(event, CallbackQuery):
                await event.answer(LOCK_TEXT, show_alert=True)
            else:
                await event.answer(LOCK_TEXT)
        except Exception as e:
            logger.info("panel: lock notice not sent (%s)", type(e).__name__)
        return None

    for r in routers:
        r.message.middleware(gate)
        r.callback_query.middleware(gate)
    if dp is not None:
        dp.message.middleware(dp_gate)
        dp.callback_query.middleware(dp_gate)


def stats(days: int) -> dict:
    import cost_ledger
    import subscriptions
    now = datetime.now(timezone.utc)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
    since = max(start.timestamp(), subscriptions.stats_start())   # never before the statistics' start (8 Dec 2026)
    start = datetime.fromtimestamp(since, timezone.utc)
    base = subscriptions.get_bot_stats()
    idx = subscriptions._load_index()
    new_users = sum(1 for e in idx.values() if isinstance(e, dict) and (e.get("first_seen") or 0) >= since)
    costs = cost_ledger.summarize_costs(days=(time.time() - since) / 86400, since=since)
    by_feature = sorted(((f, round(u, 2)) for f, u in (costs.get("by_feature") or {}).items()), key=lambda r: -r[1])
    return {"basis": "UTC days", "since": start.isoformat(), "stats_since": base["stats_since"],
            "users_total": base["total_users"],
            "premium_users": base["premium_users"], "active_7d": base["active_7d"], "active_30d": base["active_30d"],
            "new_users": new_users, "ai_cost_usd": round(costs.get("total_usd") or 0.0, 2),
            "ai_calls": costs.get("calls") or 0, "cost_by_feature": [list(r) for r in by_feature[:8]]}


def _client_ip(request) -> str:
    for name in ("x-real-ip", "x-forwarded-for"):
        vals = [p.strip() for p in (request.headers.get(name) or "").split(",") if p.strip()]
        if vals:
            return vals[-1][:64]
    return (request.client.host if request.client else "?")[:64]


async def http_panel_stats(request):
    from starlette.responses import JSONResponse
    key = panel_key()
    if not key:
        return JSONResponse({"detail": "Not found."}, status_code=404)
    supplied = (request.headers.get("x-api-key") or "").encode("utf-8", "replace")
    if not supplied or not hmac.compare_digest(supplied, key.encode()):
        ip, now = _client_ip(request), time.monotonic()
        hits = _BAD_KEY.setdefault(ip, collections.deque())
        while hits and hits[0] <= now - 600:
            hits.popleft()
        hits.append(now)
        if len(_BAD_KEY) > 5000:
            _BAD_KEY.clear()
        if len(hits) > 20:
            return JSONResponse({"detail": "Too many attempts."}, status_code=429)
        return JSONResponse({"detail": "Unauthorized."}, status_code=401)
    days = request.query_params.get("days", "1")
    if days not in ("1", "7", "30"):
        return JSONResponse({"detail": "days must be 1, 7 or 30."}, status_code=400)
    data = await asyncio.to_thread(stats, int(days))
    return JSONResponse(data, headers={"Cache-Control": "no-store"})
