"""
Lightweight running log of estimated Claude/Voyage API spend, feeding the
admin panel's cost dashboard (see admin_flow.py). Every logging call is
best-effort and wrapped by its caller in a broad try/except -- a bug here
must never take down the actual feature it's instrumenting, the same
principle telegram_helpers.py and chapter_ai.py already apply to progress
callbacks.

Deliberately a flat append-only JSONL file rather than a database: this bot
already persists everything else (library.py, subscriptions.py) as small
per-purpose JSON/JSONL files, and cost entries are write-once, read-rarely
(only when the admin opens the cost dashboard).

Token counts are read from each Claude response's own `.usage` field (real
usage, not an estimate of input size) where the SDK provides it -- getattr()
with defaults throughout so an older/stubbed response object without a
`.usage` attribute just logs nothing instead of raising.
"""

import contextvars
import json
import logging
import os
import threading
import time

import model_choice

from config import (
    STORAGE_DIR,
    CLAUDE_INPUT_PRICE_PER_MILLION_USD,
    CLAUDE_OUTPUT_PRICE_PER_MILLION_USD,
    CLAUDE_MODEL_PRICES_USD,
    CLAUDE_CACHE_READ_MULTIPLIER,
    CLAUDE_CACHE_WRITE_MULTIPLIER,
    VOYAGE_PRICE_PER_MILLION_USD,
    VOYAGE_RERANK_PRICE_PER_MILLION_USD,
)

logger = logging.getLogger(__name__)

_ADMIN_DIR = os.path.join(STORAGE_DIR, "_admin")
_LOG_PATH = os.path.join(_ADMIN_DIR, "cost_log.jsonl")

# Who the work is for: set once per request (webapp_api.require_user) or per
# Telegram update (bot.py's middleware), so every AI call made while serving
# it -- in that coroutine, its worker threads (asyncio.to_thread copies the
# context) and background jobs it starts -- is charged to that user without
# every call site passing a user id along.
current_user: contextvars.ContextVar = contextvars.ContextVar("cost_user", default=None)


def _who(user_id):
    return user_id if user_id is not None else current_user.get()


# Spend per user id per UTC day, kept in memory so the credit check that
# runs before every AI action (subscriptions.credit_status) never re-reads
# the whole log: a credit month starts on any day of the month (the day the
# plan started), so totals are kept by day and summed over the days asked
# for. Built from the log on first use, then kept current by _append. The
# lock covers the file write too, so the build can never count an entry
# that _append is about to add again.
_day_lock = threading.Lock()
_day_totals: dict[int, dict[str, float]] | None = None


def day_key(ts: float) -> str:
    t = time.gmtime(ts)
    return f"{t.tm_year:04d}-{t.tm_mon:02d}-{t.tm_mday:02d}"


def _ensure_days() -> None:
    """Caller holds _day_lock."""
    global _day_totals
    if _day_totals is not None:
        return
    totals: dict[int, dict[str, float]] = {}
    if os.path.exists(_LOG_PATH):
        try:
            with open(_LOG_PATH) as f:
                for line in f:
                    try:
                        entry = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    uid = entry.get("user_id")
                    if uid is None:
                        continue
                    days = totals.setdefault(int(uid), {})
                    key = day_key(entry.get("ts", 0))
                    days[key] = days.get(key, 0.0) + float(entry.get("usd") or 0.0)
        except OSError:
            logger.exception("Failed to read cost ledger for per-day totals")
    _day_totals = totals


def spend_between(user_ids, start_ts: float, end_ts: float | None = None) -> float:
    """
    What these user ids (one account's Telegram and website ids) cost from
    the UTC day of `start_ts` up to (not including) the day of `end_ts`
    (default: through today). Day-granular on purpose: credit months start
    at 00:00 UTC.
    """
    ids = {int(u) for u in user_ids if u}
    first = day_key(start_ts)
    stop = day_key(end_ts) if end_ts is not None else None
    with _day_lock:
        _ensure_days()
        total = 0.0
        for u in ids:
            for key, usd in _day_totals.get(u, {}).items():
                if key >= first and (stop is None or key < stop):
                    total += usd
        return total


def _append(entry: dict) -> None:
    with _day_lock:
        try:
            os.makedirs(_ADMIN_DIR, exist_ok=True)
            with open(_LOG_PATH, "a") as f:
                f.write(json.dumps(entry) + "\n")
        except OSError:
            logger.exception("Failed to append to cost ledger (non-fatal)")
            return
        uid = entry.get("user_id")
        if uid is not None and _day_totals is not None:
            days = _day_totals.setdefault(int(uid), {})
            key = day_key(entry.get("ts", 0))
            days[key] = days.get(key, 0.0) + float(entry.get("usd") or 0.0)


def record_carried(user_id: int, usd: float, from_user_id: int) -> None:
    """
    Spend moved onto an account's data id from the Telegram id it was made
    under (data_migration, once per id). Counted in that user's totals and
    credits; left out of the overall totals, where the original entries
    already are.
    """
    _append({"ts": time.time(), "kind": "carried", "feature": "carried_over", "user_id": int(user_id),
             "carried_from": int(from_user_id), "usd": float(usd)})


def spend_since(user_id: int, start_ts: float) -> float:
    """What one user id cost from this exact moment on (reads the log; spend_between is by whole days)."""
    total = 0.0
    with _day_lock:
        try:
            with open(_LOG_PATH) as f:
                for line in f:
                    try:
                        e = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if e.get("user_id") == int(user_id) and e.get("ts", 0) >= start_ts:
                        total += float(e.get("usd") or 0.0)
        except OSError:
            pass
    return total


def has_carry(user_id: int, from_user_id: int) -> bool:
    """True when record_carried(user_id, ..., from_user_id) was already written (reads the log)."""
    with _day_lock:
        try:
            with open(_LOG_PATH) as f:
                for line in f:
                    if '"carried"' not in line:
                        continue
                    try:
                        e = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if (e.get("kind") == "carried" and e.get("user_id") == int(user_id)
                            and e.get("carried_from") == int(from_user_id)):
                        return True
        except OSError:
            pass
    return False


def _claude_prices(model) -> tuple[float, float]:
    """(input, output) USD per million tokens for this model name."""
    name = str(model or "")
    for prefix, prices in CLAUDE_MODEL_PRICES_USD.items():
        if name.startswith(prefix):
            return prices
    return CLAUDE_INPUT_PRICE_PER_MILLION_USD, CLAUDE_OUTPUT_PRICE_PER_MILLION_USD


def record_claude_response(feature: str, response, user_id: int | None = None) -> float:
    """
    Log the real cost of one Claude API call, read from response.usage.
    Returns the estimated USD cost (0.0 if the response has no usable usage
    info, e.g. a test stub's fake response).
    """
    usage = getattr(response, "usage", None)
    input_tokens = getattr(usage, "input_tokens", None) if usage else None
    output_tokens = getattr(usage, "output_tokens", None) if usage else None
    if not isinstance(input_tokens, int) or not isinstance(output_tokens, int):
        return 0.0
    # With prompt caching, input_tokens is only the uncached part: what was
    # written to or read from the cache is reported (and billed) separately.
    cache_write = getattr(usage, "cache_creation_input_tokens", None) or 0
    cache_read = getattr(usage, "cache_read_input_tokens", None) or 0
    cache_write = cache_write if isinstance(cache_write, int) else 0
    cache_read = cache_read if isinstance(cache_read, int) else 0

    model = getattr(response, "model", None)
    in_price, out_price = _claude_prices(model)
    usd = (
        (input_tokens + cache_write * CLAUDE_CACHE_WRITE_MULTIPLIER + cache_read * CLAUDE_CACHE_READ_MULTIPLIER)
        / 1_000_000 * in_price
        + output_tokens / 1_000_000 * out_price
    )
    if model_choice.trial_active():
        model_choice.note(usd, input_tokens, output_tokens)
        feature = "model_trial"  # kept apart from the real features' spend
    entry = {
        "ts": time.time(),
        "kind": "claude",
        "feature": feature,
        "user_id": _who(user_id),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "usd": usd,
    }
    if cache_write or cache_read:
        entry["cache_write_tokens"] = cache_write
        entry["cache_read_tokens"] = cache_read
    if isinstance(model, str):
        entry["model"] = model
    _append(entry)
    return usd


def record_voyage_tokens(feature: str, total_tokens: int, user_id: int | None = None, rerank: bool = False) -> float:
    """Log a Voyage cost from the token count Voyage reports (embedding, or reranking at its own price)."""
    if not isinstance(total_tokens, int) or total_tokens <= 0:
        return 0.0
    usd = total_tokens / 1_000_000 * (VOYAGE_RERANK_PRICE_PER_MILLION_USD if rerank else VOYAGE_PRICE_PER_MILLION_USD)
    if model_choice.trial_active():
        model_choice.note_search(usd)
        feature = "model_trial"
    _append(
        {
            "ts": time.time(),
            "kind": "voyage",
            "feature": feature,
            "user_id": _who(user_id),
            "tokens": total_tokens,
            "usd": usd,
        }
    )
    return usd


def record_speech(feature: str, usd: float, user_id: int | None = None) -> float:
    """Log what a voice call costs at list price (case_voice.py)."""
    _append({"ts": time.time(), "kind": "speech", "feature": feature, "user_id": _who(user_id), "usd": usd})
    return usd


def is_admin_entry(entry) -> bool:
    """Panel statistics (owner, 14 Dec 2026): a call made by the admin (an ADMIN_USER_IDS id), or by no user at all
    (start-up checks, background jobs), counts as "Admin and system"; everyone else's as "Customers"."""
    from config import ADMIN_USER_IDS
    uid = entry.get("user_id")
    if uid is None:
        return True
    try:
        return int(uid) in ADMIN_USER_IDS
    except (TypeError, ValueError):
        return False


def summarize_costs(days: int = 30, since: float | None = None) -> dict:
    """
    Returns {"total_usd": float, "calls": int, "by_feature": {feature: usd}}
    for entries logged in the last `days` days. Used by the admin panel's
    cost dashboard -- reads the whole log file on each call, which is fine
    at this bot's scale (a few thousand lines is a trivial read) and keeps
    the log itself dead simple (no rotation/compaction logic needed yet).
    """
    cutoff = time.time() - days * 86400
    if since is not None:
        cutoff = max(cutoff, since)   # the statistics' start (subscriptions.stats_start); model_trial passes none
    total = 0.0
    calls = 0
    admin_usd = 0.0
    admin_calls = 0
    by_feature: dict[str, float] = {}

    if not os.path.exists(_LOG_PATH):
        return {"total_usd": 0.0, "calls": 0, "by_feature": {}, "admin_usd": 0.0, "admin_calls": 0}

    try:
        with open(_LOG_PATH) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if entry.get("ts", 0) < cutoff or entry.get("kind") == "carried":
                    continue
                usd = entry.get("usd", 0.0)
                feature = entry.get("feature", "other")
                total += usd
                calls += 1
                if is_admin_entry(entry):
                    admin_usd += usd
                    admin_calls += 1
                by_feature[feature] = by_feature.get(feature, 0.0) + usd
    except OSError:
        logger.exception("Failed to read cost ledger")

    return {"total_usd": total, "calls": calls, "by_feature": by_feature, "admin_usd": admin_usd, "admin_calls": admin_calls}


def daily(start_ts: float, end_ts: float) -> dict:
    """📊 Statistics (panel G10): one pass over the log for start_ts <= ts < end_ts (carried credit left out, as in
    summarize_costs): {"days": {UTC day: [usd, calls]}, "by_feature": {feature: [usd, calls]},
    "by_feature_day": {feature: {UTC day: [usd, calls]}}, "by_who_day": {"customers"|"admin": {UTC day: [usd, calls]}}}."""
    out = {"days": {}, "by_feature": {}, "by_feature_day": {}, "by_who_day": {"customers": {}, "admin": {}}}
    if not os.path.exists(_LOG_PATH):
        return out
    try:
        with open(_LOG_PATH) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                    ts = float(entry.get("ts", 0))
                except (json.JSONDecodeError, TypeError, ValueError, AttributeError):
                    continue
                if not start_ts <= ts < end_ts or entry.get("kind") == "carried":
                    continue
                try:
                    usd = float(entry.get("usd", 0.0) or 0.0)
                except (TypeError, ValueError):
                    usd = 0.0
                feature = str(entry.get("feature", "other"))
                day = day_key(ts)
                d = out["days"].setdefault(day, [0.0, 0])
                d[0] += usd
                d[1] += 1
                fe = out["by_feature"].setdefault(feature, [0.0, 0])
                fe[0] += usd
                fe[1] += 1
                fd = out["by_feature_day"].setdefault(feature, {}).setdefault(day, [0.0, 0])
                fd[0] += usd
                fd[1] += 1
                wd = out["by_who_day"]["admin" if is_admin_entry(entry) else "customers"].setdefault(day, [0.0, 0])
                wd[0] += usd
                wd[1] += 1
    except OSError:
        logger.exception("Failed to read cost ledger")
    return out


def user_costs(user_ids, days: int | None = None) -> dict:
    """
    What these user ids (an account's Telegram id and website id) have cost:
    {"total_usd", "calls", "by_feature": {feature: {"usd", "calls"}},
     "last_30d_usd", "since": first ts or None}. Calls logged before the
    user was recorded on every call are not included.
    """
    ids = {int(u) for u in user_ids if u}
    out = {"total_usd": 0.0, "calls": 0, "by_feature": {}, "last_30d_usd": 0.0, "since": None}
    if not ids or not os.path.exists(_LOG_PATH):
        return out
    now = time.time()
    cutoff = now - days * 86400 if days else 0
    try:
        with open(_LOG_PATH) as f:
            for line in f:
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                uid = entry.get("user_id")
                if uid is None or int(uid) not in ids or entry.get("ts", 0) < cutoff:
                    continue
                usd = float(entry.get("usd") or 0.0)
                feat = entry.get("feature") or "other"
                row = out["by_feature"].setdefault(feat, {"usd": 0.0, "calls": 0})
                row["usd"] += usd
                row["calls"] += 1
                out["total_usd"] += usd
                out["calls"] += 1
                if entry.get("ts", 0) >= now - 30 * 86400:
                    out["last_30d_usd"] += usd
                if out["since"] is None or entry.get("ts", now) < out["since"]:
                    out["since"] = entry.get("ts")
    except OSError:
        logger.exception("Failed to read cost ledger")
    out["by_feature"] = dict(sorted(out["by_feature"].items(), key=lambda kv: -kv[1]["usd"]))
    return out


def costs_by_user(days: int | None = None) -> dict:
    """{user_id: usd} for every user in the log (one pass), for the accounts list."""
    totals: dict[int, float] = {}
    if not os.path.exists(_LOG_PATH):
        return totals
    cutoff = time.time() - days * 86400 if days else 0
    try:
        with open(_LOG_PATH) as f:
            for line in f:
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                uid = entry.get("user_id")
                if uid is None or entry.get("ts", 0) < cutoff:
                    continue
                totals[int(uid)] = totals.get(int(uid), 0.0) + float(entry.get("usd") or 0.0)
    except OSError:
        logger.exception("Failed to read cost ledger")
    return totals
