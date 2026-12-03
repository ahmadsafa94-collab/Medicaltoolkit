"""
Finished AI results kept for reuse, so the same request is not paid for twice.

Two shapes:

* get/put -- one result per key. For work whose answer should be the same
  for everyone who asks: the summary of a library book's chapter, an
  interaction check of the same drugs.
* pool_take/pool_add -- several results per key, each user getting one they
  have not had yet. For work where a repeat would be noticed: quizzes.

Nothing here changes what the AI is asked or which model answers: a reused
result is one the same prompt produced earlier. The key carries everything
that goes into the prompt, plus VERSION -- raise it when a prompt or model
changes so results written under the old one stop being served.
"""

import hashlib
import json
import logging
import os
import tempfile
import threading
import time

from config import STORAGE_DIR

logger = logging.getLogger(__name__)

VERSION = 1
_DIR = os.path.join(STORAGE_DIR, "_ai_cache")
_lock = threading.RLock()


def _digest(kind: str, parts) -> str:
    raw = json.dumps([VERSION, kind, parts], sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:28]


def _path(kind: str, parts) -> str:
    return os.path.join(_DIR, kind, _digest(kind, parts) + ".json")


def _read(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write(path: str, data) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def get(kind: str, parts, max_age_seconds: float | None = None):
    """The stored result, or None. Never raises."""
    try:
        data = _read(_path(kind, parts))
        if not isinstance(data, dict) or "value" not in data:
            return None
        if max_age_seconds is not None and time.time() - data.get("at", 0) > max_age_seconds:
            return None
        logger.info("AI REUSE hit kind=%s", kind)
        return data["value"]
    except Exception:
        logger.exception("AI reuse lookup failed (non-fatal)")
        return None


def put(kind: str, parts, value) -> None:
    try:
        with _lock:
            _write(_path(kind, parts), {"at": time.time(), "value": value})
    except Exception:
        logger.exception("AI reuse save failed (non-fatal)")


# ---------------------------------------------------------------------------
# Pools
# ---------------------------------------------------------------------------

def _seen_path(user_id: int) -> str:
    return os.path.join(_DIR, "_seen", f"{int(user_id)}.json")


def _mark_seen(user_id: int, token: str) -> None:
    path = _seen_path(user_id)
    seen = _read(path)
    seen = seen if isinstance(seen, list) else []
    if token not in seen:
        seen.append(token)
        _write(path, seen[-5000:])


def pool_take(kind: str, parts, user_id: int):
    """A pooled result this user has not been given yet (now marked as given), or None."""
    try:
        with _lock:
            digest = _digest(kind, parts)
            data = _read(_path(kind, parts))
            items = data.get("items") if isinstance(data, dict) else None
            if not items:
                return None
            seen = _read(_seen_path(user_id))
            seen = set(seen) if isinstance(seen, list) else set()
            for item in items:
                token = f"{kind}:{digest}:{item['id']}"
                if token not in seen:
                    _mark_seen(user_id, token)
                    logger.info("AI REUSE hit kind=%s", kind)
                    return item["value"]
            return None
    except Exception:
        logger.exception("AI reuse pool lookup failed (non-fatal)")
        return None


def pool_add(kind: str, parts, value, user_id: int, cap: int = 20) -> None:
    """Adds a freshly made result to the pool (if there is room) as already given to its maker."""
    try:
        with _lock:
            digest = _digest(kind, parts)
            path = _path(kind, parts)
            data = _read(path)
            data = data if isinstance(data, dict) and isinstance(data.get("items"), list) else {"items": [], "next": 1}
            if len(data["items"]) >= cap:
                return
            item_id = data.get("next", len(data["items"]) + 1)
            data["items"].append({"id": item_id, "at": time.time(), "value": value})
            data["next"] = item_id + 1
            _write(path, data)
            _mark_seen(user_id, f"{kind}:{digest}:{item_id}")
    except Exception:
        logger.exception("AI reuse pool save failed (non-fatal)")
