"""
📊 Visits (owner, 8 Dec 2026: "how many times the bot or the website were visited and what was viewed").

Counted per UTC day for the admin panel's Toolkit card (panel_link.stats), in three channels:

  * "bot"     -- the Telegram bot: every message or button press of a user is an action, counted under the feature
                 that answered it (the aiogram handler's name, made readable). Typed text is never kept.
  * "miniapp" -- the Mini App inside Telegram,
  * "website" -- medicaltoolkit.app in a browser (or the Android app): each start of the page is an open
                 (POST /api/visit {"view": "open"}) and each screen shown is a view of that screen (showView's id).

People are counted once a day per channel by a salted hash (a new salt every day, never stored), so no id, address or
name is kept. Admins are left out. Stored in STORAGE_DIR/_admin/visits.db: hits(day, channel, item, n) and
people(day, channel, who). Nothing is ever deleted (a few rows a day).
"""

import hashlib
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

from config import STORAGE_DIR

logger = logging.getLogger(__name__)

CHANNELS = ("bot", "miniapp", "website")
_LOCK = threading.Lock()
_SALT = {"day": "", "salt": b""}
_VIEW_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS hits (day TEXT NOT NULL, channel TEXT NOT NULL, item TEXT NOT NULL, n INTEGER NOT NULL,
                                 PRIMARY KEY (day, channel, item));
CREATE TABLE IF NOT EXISTS people (day TEXT NOT NULL, channel TEXT NOT NULL, who TEXT NOT NULL,
                                   PRIMARY KEY (day, channel, who));
"""
_READY = {"path": ""}


def _path() -> str:
    return os.path.join(STORAGE_DIR, "_admin", "visits.db")


def _db():
    path = _path()
    conn = sqlite3.connect(path, timeout=5)
    if _READY["path"] != path:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        conn.executescript(_SCHEMA)
        _READY["path"] = path
    return conn


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _who(day: str, raw: str) -> str:
    if _SALT["day"] != day:
        _SALT.update(day=day, salt=secrets.token_bytes(16))
    return hashlib.sha256(_SALT["salt"] + str(raw).encode()).hexdigest()[:24]


def record(channel: str, item: str, who=None) -> None:
    """One action / open / view. Never raises."""
    if channel not in CHANNELS:
        return
    try:
        day = _today()
        with _LOCK:
            conn = _db()
            try:
                conn.execute("INSERT INTO hits (day, channel, item, n) VALUES (?, ?, ?, 1) ON CONFLICT(day, channel, item) "
                             "DO UPDATE SET n = n + 1", (day, channel, str(item)[:60]))
                if who is not None and str(who):
                    conn.execute("INSERT OR IGNORE INTO people (day, channel, who) VALUES (?, ?, ?)",
                                 (day, channel, _who(day, who)))
                conn.commit()
            finally:
                conn.close()
    except Exception:
        logger.exception("visits: not recorded")


def feature_name(callback) -> str:
    """A handler function's name as a feature: handle_drug_question -> "drug question"."""
    name = getattr(callback, "__name__", "") or "other"
    name = re.sub(r"^(handle|btn|cb|on|cmd|show|open)_", "", name)
    return name.replace("_", " ").strip()[:60] or "other"


def summary(since_day: str) -> dict:
    """Per channel since the UTC day `since_day` (inclusive): visits (opens; for the bot: actions), people (summed per
    day: someone on two days counts twice), and the most viewed screens / used features."""
    out = {}
    try:
        with _LOCK:
            conn = _db()
            try:
                for ch in CHANNELS:
                    rows = conn.execute("SELECT item, SUM(n) FROM hits WHERE day >= ? AND channel = ? GROUP BY item",
                                        (since_day, ch)).fetchall()
                    people = conn.execute("SELECT COUNT(*) FROM people WHERE day >= ? AND channel = ?",
                                          (since_day, ch)).fetchone()[0]
                    items = {k: int(n or 0) for k, n in rows}
                    if ch == "bot":
                        visits = sum(items.values())
                        top = sorted(items.items(), key=lambda r: -r[1])
                    else:
                        visits = items.pop("open", 0)
                        top = sorted(items.items(), key=lambda r: -r[1])
                    out[ch] = {"visits": visits, "people": int(people or 0), "top": [[k, n] for k, n in top[:8]]}
            finally:
                conn.close()
    except Exception:
        logger.exception("visits: summary failed")
        out = {ch: {"visits": 0, "people": 0, "top": []} for ch in CHANNELS}
    return out


def daily(first_day: str, last_day: str) -> dict:
    """📊 Statistics (panel G10): per UTC day first_day..last_day (inclusive) and channel, [visits, people] (visits as in
    summary: the bot's actions, the Mini App's and the website's opens), and each channel's top items over the range.
    {"days": {day: {channel: [visits, people]}}, "top": {channel: [[item, n], ...]}}."""
    out = {"days": {}, "top": {ch: [] for ch in CHANNELS}}
    try:
        with _LOCK:
            conn = _db()
            try:
                for day, ch, n in conn.execute(
                        "SELECT day, channel, SUM(CASE WHEN channel = 'bot' OR item = 'open' THEN n ELSE 0 END) FROM hits "
                        "WHERE day BETWEEN ? AND ? GROUP BY day, channel", (first_day, last_day)):
                    if ch in CHANNELS:
                        out["days"].setdefault(day, {}).setdefault(ch, [0, 0])[0] = int(n or 0)
                for day, ch, n in conn.execute("SELECT day, channel, COUNT(*) FROM people WHERE day BETWEEN ? AND ? "
                                               "GROUP BY day, channel", (first_day, last_day)):
                    if ch in CHANNELS:
                        out["days"].setdefault(day, {}).setdefault(ch, [0, 0])[1] = int(n or 0)
                for ch in CHANNELS:
                    rows = conn.execute("SELECT item, SUM(n) FROM hits WHERE day BETWEEN ? AND ? AND channel = ? "
                                        "AND (channel = 'bot' OR item != 'open') GROUP BY item ORDER BY SUM(n) DESC LIMIT 8",
                                        (first_day, last_day, ch)).fetchall()
                    out["top"][ch] = [[k, int(n or 0)] for k, n in rows]
            finally:
                conn.close()
    except Exception:
        logger.exception("visits: daily failed")
        out = {"days": {}, "top": {ch: [] for ch in CHANNELS}}
    return out


def install_bot(dp) -> None:
    """An inner middleware on the dispatcher's messages and button presses: the handler that answered is the feature."""
    import subscriptions

    async def count(handler, event, data):
        user = getattr(event, "from_user", None)
        if user is not None and not getattr(user, "is_bot", False) and not subscriptions.is_admin(user.id):
            h = data.get("handler")
            record("bot", feature_name(getattr(h, "callback", None)), user.id)
        return await handler(event, data)

    # aiogram applies a router's inner middlewares to the handlers of every router included in it, so the dispatcher's
    # own is enough (and once only: install_bot is called once at start)
    dp.message.middleware(count)
    dp.callback_query.middleware(count)


def view_name(raw) -> str:
    """A screen id from the page (view-books -> "books"); anything odd -> ""."""
    v = str(raw or "").strip().lower()
    if v.startswith("view-"):
        v = v[5:]
    return v if _VIEW_RE.fullmatch(v) else ""
