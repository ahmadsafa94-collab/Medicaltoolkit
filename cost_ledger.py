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

from config import (
    STORAGE_DIR,
    CLAUDE_INPUT_PRICE_PER_MILLION_USD,
    CLAUDE_OUTPUT_PRICE_PER_MILLION_USD,
    CLAUDE_MODEL_PRICES_USD,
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


# This calendar month's spend per user id, kept in memory so the per-call
# budget check (subscriptions.answer_model) never re-reads the whole log.
# Built from the log the first time it's needed in a month, then kept
# current by _append. The lock covers the file write too, so a rebuild can
# never count an entry that _append is about to add again.
_month_lock = threading.Lock()
_month_key: str | None = None
_month_totals: dict[int, float] = {}


def _month_of(ts: float) -> str:
    t = time.gmtime(ts)
    return f"{t.tm_year:04d}-{t.tm_mon:02d}"


def _ensure_month() -> None:
    """Caller holds _month_lock."""
    global _month_key, _month_totals
    key = _month_of(time.time())
    if key == _month_key:
        return
    totals: dict[int, float] = {}
    if os.path.exists(_LOG_PATH):
        try:
            with open(_LOG_PATH) as f:
                for line in f:
                    try:
                        entry = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    uid = entry.get("user_id")
                    if uid is None or _month_of(entry.get("ts", 0)) != key:
                        continue
                    totals[int(uid)] = totals.get(int(uid), 0.0) + float(entry.get("usd") or 0.0)
        except OSError:
            logger.exception("Failed to read cost ledger for this month's totals")
    _month_key, _month_totals = key, totals


def month_spend(user_ids) -> float:
    """What these user ids (one account's Telegram and website ids) have cost this calendar month (UTC)."""
    ids = {int(u) for u in user_ids if u}
    with _month_lock:
        _ensure_month()
        return sum(_month_totals.get(u, 0.0) for u in ids)


def month_spend_by_user() -> dict:
    """{user_id: usd} for this calendar month, for the admin's user list."""
    with _month_lock:
        _ensure_month()
        return dict(_month_totals)


def _append(entry: dict) -> None:
    with _month_lock:
        try:
            os.makedirs(_ADMIN_DIR, exist_ok=True)
            with open(_LOG_PATH, "a") as f:
                f.write(json.dumps(entry) + "\n")
        except OSError:
            logger.exception("Failed to append to cost ledger (non-fatal)")
            return
        uid = entry.get("user_id")
        if uid is not None and _month_key == _month_of(entry.get("ts", 0)):
            _month_totals[int(uid)] = _month_totals.get(int(uid), 0.0) + float(entry.get("usd") or 0.0)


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

    model = getattr(response, "model", None)
    in_price, out_price = _claude_prices(model)
    usd = input_tokens / 1_000_000 * in_price + output_tokens / 1_000_000 * out_price
    entry = {
        "ts": time.time(),
        "kind": "claude",
        "feature": feature,
        "user_id": _who(user_id),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "usd": usd,
    }
    if isinstance(model, str):
        entry["model"] = model
    _append(entry)
    return usd


def record_voyage_tokens(feature: str, total_tokens: int, user_id: int | None = None, rerank: bool = False) -> float:
    """Log a Voyage cost from the token count Voyage reports (embedding, or reranking at its own price)."""
    if not isinstance(total_tokens, int) or total_tokens <= 0:
        return 0.0
    usd = total_tokens / 1_000_000 * (VOYAGE_RERANK_PRICE_PER_MILLION_USD if rerank else VOYAGE_PRICE_PER_MILLION_USD)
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


def summarize_costs(days: int = 30) -> dict:
    """
    Returns {"total_usd": float, "calls": int, "by_feature": {feature: usd}}
    for entries logged in the last `days` days. Used by the admin panel's
    cost dashboard -- reads the whole log file on each call, which is fine
    at this bot's scale (a few thousand lines is a trivial read) and keeps
    the log itself dead simple (no rotation/compaction logic needed yet).
    """
    cutoff = time.time() - days * 86400
    total = 0.0
    calls = 0
    by_feature: dict[str, float] = {}

    if not os.path.exists(_LOG_PATH):
        return {"total_usd": 0.0, "calls": 0, "by_feature": {}}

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
                if entry.get("ts", 0) < cutoff:
                    continue
                usd = entry.get("usd", 0.0)
                feature = entry.get("feature", "other")
                total += usd
                calls += 1
                by_feature[feature] = by_feature.get(feature, 0.0) + usd
    except OSError:
        logger.exception("Failed to read cost ledger")

    return {"total_usd": total, "calls": calls, "by_feature": by_feature}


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
