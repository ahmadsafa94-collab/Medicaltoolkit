"""
🔐 The owner's admin panel (lives on @MedicAccounts_bot, admin.medicaccounts.app; Medic-ChatBot MAP.md section G).

Links, all with PANEL_TOOLKIT_KEY (the same value is set on the shop bot; at least 16 characters; while it is
unset nothing here does anything and GET /api/panel/stats answers 404):

  * GET /api/panel/stats?days=1|7|30 -- the panel's dashboard card (users, premium, active, new users, AI cost).
    Read-only. Days are counted in UTC (1 = since 00:00 UTC today). ?from=YYYY-MM-DD&to=YYYY-MM-DD instead: the
    panel's 📊 Statistics (G10), per UTC day (stats_range; at most 400 days, from the statistics' start).
  * /api/panel/accounts... -- the panel's 🩺 Toolkit tab (owner, 23 Dec 2026): the customers' accounts, their details and
    usage, and creating or changing one (webapp_api.panel_admin runs the app's own admin actions). They work while the
    lock below is on: the panel is the trusted place, and asks its owner for a passkey before every change.
  * the panel's 🔒 Lock Telegram admin switch, read from the shop (GET <PANEL_SHOP_URL>/api/panel/lock) and cached
    LOCK_CACHE_SECONDS. While it is on, the admin's Telegram admin panel (admin_flow), the appeal decisions and the
    admin endpoints of the Mini App and the website are refused with LOCK_TEXT; using the bot as a reader is not.
    (The website is included: a website admin session can be made from Telegram alone, by setting an admin account's
    password from the Telegram admin panel before the lock.) The last clear answer is kept in
    STORAGE_DIR/_admin/panel_lock.json: once "locked" was read it stays locked until the shop answers "unlocked" (also
    when its panel is switched off: 200 "panel": "off"; a 404 is no answer). Only when it was never read, or was last "unlocked", does a shop that can't be reached count as
    unlocked (security review M1, 8 Dec 2026).
  * 📥 the panel's Inbox (MAP G6): every message this bot sends an admin (the shared Bot's request middleware) is
    queued and posted to <PANEL_SHOP_URL>/api/panel/inbox within seconds (50 a call; the shop stores an id once, so a
    failed post is retried; one message sent to several admins is one item). A message sent by the very task handling
    an admin's own update or Mini App call is an answer, not a notification, and isn't kept; work it starts on its own
    is. The queue is in memory (OUTBOX_MAX): items queued in the seconds before a restart can be missing from the
    panel, never from Telegram.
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


def stats(days) -> dict:
    """days: 1 / 7 / 30, or "all" (everything since the statistics' start)."""
    import cost_ledger
    import subscriptions
    import visits
    now = datetime.now(timezone.utc)
    if days == "all":
        start = datetime.fromtimestamp(subscriptions.stats_start(), timezone.utc)
    else:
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
            "ai_calls": costs.get("calls") or 0,
            "ai_cost_admin": round(costs.get("admin_usd") or 0.0, 2), "ai_calls_admin": costs.get("admin_calls") or 0,
            "ai_cost_customers": round((costs.get("total_usd") or 0.0) - (costs.get("admin_usd") or 0.0), 2),
            "ai_calls_customers": (costs.get("calls") or 0) - (costs.get("admin_calls") or 0),
            "cost_by_feature": [list(r) for r in by_feature[:8]],
            "visits": visits.summary(start.date().isoformat())}


STATS_MAX_DAYS = 400
STATS_CACHE_SECONDS = 60
_RANGE_CACHE: dict = {}


def _range_args(params) -> tuple:
    """(first, last) dates of ?from=&to= (UTC days; the shop's tz is ignored here), or raises ValueError(why)."""
    import re
    from datetime import date
    out = []
    for name in ("from", "to"):
        v = params.get(name) or ""
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
            raise ValueError(f"{name} must be YYYY-MM-DD.")
        try:
            out.append(date.fromisoformat(v))
        except ValueError:
            raise ValueError(f"{name} is not a real day.")
    first, last = out
    if first > last:
        raise ValueError("from is after to.")
    if first < date(2020, 1, 1):
        raise ValueError("from is too early.")
    if (last - first).days + 1 > STATS_MAX_DAYS:
        raise ValueError(f"Pick at most {STATS_MAX_DAYS} days.")
    today = datetime.now(timezone.utc).date()   # review M2: nothing after today in UTC (the shop's day can be ahead)
    clamped = last > today
    last = min(last, today)
    return min(first, last), last, clamped


def _range_counts(first, last, since: float) -> dict:
    """Per UTC day first..last: new users, visits and people per channel, AI cost and calls (nothing before `since`)."""
    import cost_ledger
    import subscriptions
    import visits
    n = (last - first).days + 1
    days = [(first + timedelta(days=i)).isoformat() for i in range(n)]
    index = {d: i for i, d in enumerate(days)}
    start = max(datetime(first.year, first.month, first.day, tzinfo=timezone.utc).timestamp(), since)
    end = datetime(last.year, last.month, last.day, tzinfo=timezone.utc).timestamp() + 86400
    keys = ("new_users", "visits_bot", "visits_miniapp", "visits_website", "people_bot", "people_miniapp",
            "people_website", "ai_cost_usd", "ai_calls", "ai_cost_customers", "ai_calls_customers",
            "ai_cost_admin", "ai_calls_admin")
    series = {k: [0] * n for k in keys}
    for e in subscriptions._load_index().values():
        try:
            t = float(e.get("first_seen") or 0) if isinstance(e, dict) else 0
        except (TypeError, ValueError):
            continue
        if start <= t < end:
            i = index.get(cost_ledger.day_key(t))
            if i is not None:
                series["new_users"][i] += 1
    v = visits.daily(days[0], days[-1])
    for day, chans in v["days"].items():
        i = index.get(day)
        if i is None:
            continue
        for ch, (vis, ppl) in chans.items():
            series["visits_" + ch][i] += vis
            series["people_" + ch][i] += ppl
    c = cost_ledger.daily(start, end)
    for day, (usd, calls) in c["days"].items():
        i = index.get(day)
        if i is not None:
            series["ai_cost_usd"][i] = round(usd, 4)
            series["ai_calls"][i] = calls
    for who, per_day in c.get("by_who_day", {}).items():   # customers vs the admin's own use (owner, 14 Dec 2026)
        for day, (usd, calls) in per_day.items():
            i = index.get(day)
            if i is not None:
                series["ai_cost_" + who][i] = round(usd, 4)
                series["ai_calls_" + who][i] = calls
    totals = {k: (round(sum(vals), 2) if k.startswith("ai_cost") else sum(vals)) for k, vals in series.items()}
    return {"days": days, "series": series, "totals": totals, "visits": v, "costs": c}


def stats_range(first, last, clamped: bool = False) -> dict:
    """📊 Statistics (panel G10): the Toolkit's numbers per UTC day for first..last (dates), clamped to the statistics'
    start (subscriptions.stats_start). The previous range of the same length is read in the same pass (one ledger and
    index read); it is None when it would start before the statistics' start. Cached STATS_CACHE_SECONDS."""
    import subscriptions
    import visits
    since = subscriptions.stats_start()
    key = (first, last, since, clamped)
    hit = _RANGE_CACHE.get(key)
    if hit and time.monotonic() - hit[0] < STATS_CACHE_SECONDS:
        return hit[1]
    start_day = datetime.fromtimestamp(since, timezone.utc).date()
    if first < start_day:
        clamped, first = True, min(start_day, last)
    n = (last - first).days + 1
    p_first = first - timedelta(days=n)
    with_prev = p_first >= start_day   # review M3: the whole previous range must be counted
    span = _range_counts(p_first if with_prev else first, last, since)
    cut = n if with_prev else 0
    days = span["days"][cut:]
    series = {k: v[cut:] for k, v in span["series"].items()}
    tot = lambda part: {k: (round(sum(v), 2) if k.startswith("ai_cost") else sum(v)) for k, v in part.items()}
    t = tot(series)
    prev = tot({k: v[:cut] for k, v in span["series"].items()}) if with_prev else None
    c = span["costs"]
    in_range = set(days)
    feats = {}
    for f, per_day in c["by_feature_day"].items():
        u = sum(x[0] for d, x in per_day.items() if d in in_range)
        k = sum(x[1] for d, x in per_day.items() if d in in_range)
        if k:
            feats[f] = (u, k)
    features = sorted(feats.items(), key=lambda kv: (-kv[1][0], kv[0]))
    by_feature = {f: [round((c["by_feature_day"][f].get(d) or [0.0])[0], 4) for d in days] for f, _ in features[:6]}
    top = visits.daily(days[0], days[-1])["top"] if with_prev else span["visits"]["top"]
    names = {"bot": "🤖 Telegram bot", "miniapp": "📱 Mini App", "website": "🌐 Website"}
    share = lambda u: round(100 * u / t["ai_cost_usd"], 1) if t["ai_cost_usd"] else 0
    breakdowns = {
        "ai_who": {"cols": ["Who", "AI cost", "Calls", "Share of AI cost %"],
                   "rows": [["Customers", t["ai_cost_customers"], t["ai_calls_customers"], share(t["ai_cost_customers"])],
                            ["Admin and system (you)", t["ai_cost_admin"], t["ai_calls_admin"], share(t["ai_cost_admin"])]]},
        "features": {"cols": ["Feature", "AI cost", "Calls"],
                     "rows": [[f, round(u, 2), k] for f, (u, k) in features[:20]]},
        "channels": {"cols": ["Place", "Visits", "People"],
                     "rows": [[names[ch], t["visits_" + ch], t["people_" + ch]] for ch in ("bot", "miniapp", "website")]},
        "top_bot": {"cols": ["Bot feature", "Actions"], "rows": top.get("bot", [])},
        "top_miniapp": {"cols": ["Mini App screen", "Views"], "rows": top.get("miniapp", [])},
        "top_website": {"cols": ["Website screen", "Views"], "rows": top.get("website", [])},
    }
    import funnel   # 📊 the funnel (owner, 17 Dec 2026): people who started in the range, and how far they got
    f_from = datetime(first.year, first.month, first.day, tzinfo=timezone.utc).timestamp()
    f_to = datetime(last.year, last.month, last.day, tzinfo=timezone.utc).timestamp() + 86400
    try:
        fun = funnel.table(f_from, f_to)
        breakdowns["tk_funnel"] = {"cols": fun["cols"], "rows": fun["rows"]}
        funnel_note = ("Funnel: counted only from " + datetime.fromtimestamp(fun["start"], timezone.utc).strftime("%d %b %Y")
                       + " on, for people who started in the range (each person once per step).")
    except Exception:
        logger.exception("funnel table failed")
        funnel_note = None
    base = subscriptions.get_bot_stats()
    out = {"ok": True, "basis": "UTC days", "from": first.isoformat(), "to": last.isoformat(), "clamped": clamped,
           "days": days, "series": series, "totals": t, "prev": prev, "unique": [],
           "breakdowns": breakdowns, "by_feature": by_feature,
           "now": {"users_total": base["total_users"], "premium_users": base["premium_users"],
                   "active_7d": base["active_7d"], "active_30d": base["active_30d"], "stats_since": base["stats_since"]},
           "notes": ["Toolkit days are UTC days.",
                     "People are counted once a day per place; a range adds the days.",
                     "Daily active users and premium over time aren't kept: active and premium are today's numbers."]
                     + ([funnel_note] if funnel_note else [])}
    if clamped and first == start_day or first == start_day and since > datetime(first.year, first.month, first.day, tzinfo=timezone.utc).timestamp():
        out["notes"].insert(0, "Counted from " + datetime.fromtimestamp(since, timezone.utc).strftime("%d %b %Y %H:%M")
                            + " UTC, the Toolkit's statistics start.")
    if len(_RANGE_CACHE) >= 32:
        _RANGE_CACHE.clear()
    _RANGE_CACHE[key] = (time.monotonic(), out)
    return out


def _client_ip(request) -> str:
    for name in ("x-real-ip", "x-forwarded-for"):
        vals = [p.strip() for p in (request.headers.get(name) or "").split(",") if p.strip()]
        if vals:
            return vals[-1][:64]
    return (request.client.host if request.client else "?")[:64]


def refuse_caller(request):
    """None when the call carries the panel's key, else the answer that refuses it (404 while the key isn't set)."""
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
    return None


async def http_panel_stats(request):
    from starlette.responses import JSONResponse
    refused = refuse_caller(request)
    if refused is not None:
        return refused
    q = request.query_params
    if "from" in q or "to" in q:   # 📊 Statistics (panel G10): a date range in UTC days
        if "days" in q:
            return JSONResponse({"detail": "Use days or from/to, not both."}, status_code=400)
        try:
            first, last, clamped = _range_args(q)
        except ValueError as e:
            return JSONResponse({"detail": str(e)}, status_code=400)
        data = await asyncio.to_thread(stats_range, first, last, clamped)
        return JSONResponse(data, headers={"Cache-Control": "no-store"})
    days = request.query_params.get("days", "1")
    if days not in ("1", "7", "30", "all"):
        return JSONResponse({"detail": "days must be 1, 7, 30 or all."}, status_code=400)
    data = await asyncio.to_thread(stats, days if days == "all" else int(days))
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


# --- 📥 the panel's Inbox (MAP G6) ------------------------------------------------------------------------------------
import contextvars  # noqa: E402
import hashlib  # noqa: E402

OUTBOX_MAX = 500
INBOX_FLUSH_SECONDS = 5
INBOX_BATCH_BYTES = 200 * 1024   # under the shop's 256 KB
_OUTBOX: collections.deque = collections.deque(maxlen=OUTBOX_MAX)
_OWNER_TASK = contextvars.ContextVar("panel_owner_task", default=None)
_INBOX_METHODS = {"SendMessage": None, "SendPhoto": "photo", "SendDocument": "document", "SendVideo": "video",
                  "SendAnimation": "video", "SendVoice": "voice", "SendAudio": "audio", "SendMediaGroup": "album"}


def _current_task():
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


def mark_owner(is_admin: bool = True) -> None:
    """The task running now answers an admin himself: its own messages to him aren't inbox items."""
    _OWNER_TASK.set(_current_task() if is_admin else None)


def _from_owner() -> bool:
    task = _OWNER_TASK.get()
    return task is not None and task is _current_task()


async def mark_update(handler, event, data):
    """Outer middleware on dp.update: remembers the task handling an admin's own update."""
    import subscriptions
    user = data.get("event_from_user")
    mark_owner(bool(user is not None and subscriptions.is_admin(user.id)))
    return await handler(event, data)


def _labels(markup) -> list:
    try:
        rows = getattr(markup, "inline_keyboard", None) or []
        return [str(getattr(b, "text", ""))[:60] for row in rows for b in row][:12]
    except Exception:
        return []


def inbox_capture(method) -> None:
    """Queues a message just sent to an admin (unless it answers that admin's own update). Never raises."""
    import subscriptions
    name = type(method).__name__
    if name not in _INBOX_METHODS or not panel_key() or _from_owner():
        return
    try:
        chat_id = int(getattr(method, "chat_id", 0))
    except (TypeError, ValueError):
        return
    if not subscriptions.is_admin(chat_id):
        return
    if name == "SendMediaGroup":
        media = getattr(method, "media", None) or []
        text = (getattr(media[0], "caption", None) if media else None) or ""
    else:
        text = getattr(method, "text", None) if name == "SendMessage" else getattr(method, "caption", None)
    text = str(text or "")[:4000]
    kind = _INBOX_METHODS[name]
    if not text.strip() and not kind:
        return
    # the same message to several admins is one item (same text within the same minute)
    digest = hashlib.sha256(f"{name}|{text}|{int(time.time() // 60)}".encode()).hexdigest()[:32]
    if any(it["id"] == "tk-" + digest for it in _OUTBOX):
        return
    item = {"id": "tk-" + digest, "text": text, "buttons": _labels(getattr(method, "reply_markup", None)),
            "at": time.time()}
    if kind:
        item["media"] = kind
    _OUTBOX.append(item)


def install_inbox(bot, dp=None) -> None:
    """The request middleware on the shared Bot (every send), and the marker on the dispatcher's updates."""
    from aiogram.client.session.middlewares.base import BaseRequestMiddleware

    class _Inbox(BaseRequestMiddleware):
        async def __call__(self, make_request, bot, method):
            response = await make_request(bot, method)
            try:
                inbox_capture(method)
            except Exception:
                logger.exception("panel: inbox capture failed")
            return response

    if not any(type(m).__name__ == "_Inbox" for m in bot.session.middleware):
        bot.session.middleware(_Inbox())
    if dp is not None:
        dp.update.outer_middleware(mark_update)


async def inbox_flush() -> int:
    """Posts what is queued, 50 at a time. Returns the last HTTP status (0: nothing was queued)."""
    import httpx
    status = 0
    while _OUTBOX:
        batch, size = [], 0
        for it in list(_OUTBOX)[:50]:
            n = len(json.dumps(it, ensure_ascii=False).encode())
            if batch and size + n > INBOX_BATCH_BYTES:
                break
            batch.append(it); size += n
        async with httpx.AsyncClient(timeout=10) as http:
            r = await http.post(shop_url() + "/api/panel/inbox", json={"items": batch}, headers={"X-Api-Key": panel_key()})
        status = r.status_code
        try:
            body = r.json()
        except ValueError:
            body = {}
        if status in (400, 413):   # the first item can never be stored: dropped
            _OUTBOX.popleft()
            continue
        # stored (200 + ok), or the shop's panel is off (503 + "panel": "off"): done with these; anything else (401,
        # 404, 429, a 503 from Railway's edge, 5xx): kept and retried
        if not ((status == 200 and body.get("ok") is True) or (status == 503 and body.get("panel") == "off")):
            break
        sent = {it["id"] for it in batch}
        while _OUTBOX and _OUTBOX[0]["id"] in sent:
            _OUTBOX.popleft()
    return status


async def inbox_loop() -> None:
    said = ""
    while panel_key():
        if _OUTBOX:
            try:
                status = await inbox_flush()
                state = "ok" if status in (0, 200) else ("panel off" if status == 503 else f"HTTP {status}")
            except Exception as e:
                state = f"failed ({type(e).__name__})"
            if state != said:
                logger.info("panel: inbox push %s", state)
                said = state
            if state != "ok":
                await asyncio.sleep(60)   # back off while the shop can\'t take them
        await asyncio.sleep(INBOX_FLUSH_SECONDS)
