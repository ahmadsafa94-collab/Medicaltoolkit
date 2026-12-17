"""
📊 The Toolkit funnel for the admin panel's Statistics → Toolkit (owner, 17 Dec 2026: "do also 5").

One row per person per step, the first time they reach it (later times change nothing), in
STORAGE_DIR/_admin/funnel.db: events(who, kind, at). Steps (KINDS):

  started   opened the bot or the app while not paying (a guest, or on free Basic days)
  feature   used an AI feature (subscriptions.consume went through)
  limit     hit a plan limit (a cap, credits, a feature not in the plan, the shelf)
  plans     saw the plans (the app's plans sheet, My Plan, the end-of-trial message)
  bought    bought a plan in the sales bot (the shop sends the buyer's Telegram id) or logged in to a paid account
  trial     the 3-day free Basic trial started (promos.py)
  imd_gift  15 free Basic days from an iMD 1-year subscription started (promos.py)

Only events from FUNNEL_START on exist (the day this was added): nothing older is guessed. Admins aren't counted.
`who` is the id the step happened under (a Telegram id, an account's data id, a website guest's id).
"""

import logging
import os
import sqlite3
import threading
import time

from config import ADMIN_USER_IDS, STORAGE_DIR

logger = logging.getLogger(__name__)

KINDS = ("started", "feature", "limit", "plans", "bought", "trial", "imd_gift")
STEPS = (("started", "1. Started"), ("feature", "2. Tried a feature"), ("limit", "3. Hit a limit"),
         ("plans", "4. Saw plans"), ("bought", "5. Bought"))

_LOCK = threading.Lock()
_SEEN: set = set()          # (who, kind) already in the table: no DB write for the 2nd..nth time
_SEEN_MAX = 300_000
_READY = {"path": ""}


def _path() -> str:
    return os.path.join(STORAGE_DIR, "_admin", "funnel.db")


def _db():
    path = _path()
    if _READY["path"] != path:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        _SEEN.clear()
    conn = sqlite3.connect(path, timeout=5)
    if _READY["path"] != path:
        conn.execute("CREATE TABLE IF NOT EXISTS events (who TEXT NOT NULL, kind TEXT NOT NULL, at REAL NOT NULL, "
                     "PRIMARY KEY (who, kind))")
        conn.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")
        conn.execute("INSERT OR IGNORE INTO meta (k, v) VALUES ('start', ?)", (str(time.time()),))
        conn.commit()
        _READY["path"] = path
    return conn


def record(who, kind: str, at: float | None = None) -> None:
    """This person reached this step (only the first time counts). Never raises."""
    if kind not in KINDS or who is None:
        return
    try:
        if int(who) in ADMIN_USER_IDS:
            return
    except (TypeError, ValueError):
        return
    key = (str(int(who)), kind)
    if key in _SEEN and _READY["path"] == _path():
        return
    try:
        with _LOCK:
            conn = _db()
            try:
                conn.execute("INSERT OR IGNORE INTO events (who, kind, at) VALUES (?, ?, ?)",
                             (key[0], kind, float(at if at is not None else time.time())))
                conn.commit()
            finally:
                conn.close()
            if len(_SEEN) > _SEEN_MAX:
                _SEEN.clear()
            _SEEN.add(key)
    except Exception:
        logger.exception("funnel: %s not recorded", kind)


def start() -> float:
    """When the funnel began counting (its first use)."""
    with _LOCK:
        conn = _db()
        try:
            row = conn.execute("SELECT v FROM meta WHERE k = 'start'").fetchone()
        finally:
            conn.close()
    return float(row[0]) if row else time.time()


def _pct(n: int, of: int):
    return round(100 * n / of, 1) if of else 0


def table(since: float, until: float) -> dict:
    """The panel's breakdown for people who STARTED in [since, until): how many reached each step (at any time up to
    now), with % of started; then the trial and iMD-bonus people of that range and how many of them bought.
    {"cols", "rows", "start"}."""
    with _LOCK:
        conn = _db()
        try:
            rows = conn.execute("SELECT who, kind, at FROM events").fetchall()
            got = conn.execute("SELECT v FROM meta WHERE k = 'start'").fetchone()
        finally:
            conn.close()
    by_kind: dict = {k: {} for k in KINDS}
    for who, kind, at in rows:
        if kind in by_kind:
            by_kind[kind][who] = at
    cohort = {w for w, at in by_kind["started"].items() if since <= at < until}
    n = len(cohort)
    out = [[label, len(cohort & set(by_kind[k])) if k != "started" else n,
            100 if k == "started" and n else _pct(len(cohort & set(by_kind[k])), n)] for k, label in STEPS]
    bought = set(by_kind["bought"])
    for kind, label in (("trial", "Free trial"), ("imd_gift", "iMD bonus")):
        people = {w for w, at in by_kind[kind].items() if since <= at < until}
        out.append([f"{label}: started", len(people), _pct(len(people & cohort), n) if n else 0])
        out.append([f"{label} → bought (% of {label.lower()} people)", len(people & bought),
                    _pct(len(people & bought), len(people))])
    return {"cols": ["Step", "Users", "% of started"], "rows": out,
            "start": float(got[0]) if got else time.time()}
