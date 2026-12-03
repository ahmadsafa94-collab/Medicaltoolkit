"""
Bug reports from the mini app / website (the bug button on every screen).

A report is what the customer typed, up to two pictures (one they attached
and the screen they were on, captured by the app), and what the app knows
about where it happened (screen, book, page, app version, recent errors).
It is saved under STORAGE_DIR/_admin/bug_reports/ and sent to every admin in
Telegram.
"""

import json
import logging
import os
import time
import uuid

from config import STORAGE_DIR

logger = logging.getLogger(__name__)

REPORTS_DIR = os.path.join(STORAGE_DIR, "_admin", "bug_reports")
MAX_TEXT = 2000
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_PER_DAY = 10
IMAGE_TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}


class BugReportError(Exception):
    pass


def _today_count(user_id: int) -> int:
    if not os.path.isdir(REPORTS_DIR):
        return 0
    since = time.time() - 86400
    n = 0
    for name in os.listdir(REPORTS_DIR):
        if not name.endswith(".json"):
            continue
        path = os.path.join(REPORTS_DIR, name)
        try:
            if os.path.getmtime(path) < since:
                continue
            with open(path) as f:
                if json.load(f).get("user_id") == user_id:
                    n += 1
        except (OSError, json.JSONDecodeError):
            pass
    return n


def save(user_id: int, who: str, text: str, context: dict, images: list[tuple[bytes, str]]) -> dict:
    """images: [(bytes, content_type)]. Returns the stored report. Blocking."""
    text = (text or "").strip()[:MAX_TEXT]
    if not text and not images:
        raise BugReportError("Describe the problem or add a screenshot.")
    if _today_count(user_id) >= MAX_PER_DAY:
        raise BugReportError("You've sent several reports today. Thank you! Please send more tomorrow.")
    os.makedirs(REPORTS_DIR, exist_ok=True)
    rid = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    files = []
    for i, (data, ctype) in enumerate(images[:2]):
        ext = IMAGE_TYPES.get(ctype)
        if not ext:
            raise BugReportError("Screenshots must be PNG, JPEG or WebP pictures.")
        if len(data) > MAX_IMAGE_BYTES:
            raise BugReportError("That screenshot is too large (8 MB at most).")
        path = os.path.join(REPORTS_DIR, f"{rid}-{i + 1}.{ext}")
        with open(path, "wb") as f:
            f.write(data)
        files.append(path)
    report = {
        "id": rid, "ts": time.time(), "user_id": user_id, "who": who, "text": text,
        "context": {k: str(v)[:500] for k, v in (context or {}).items()} if isinstance(context, dict) else {},
        "images": files,
    }
    with open(os.path.join(REPORTS_DIR, f"{rid}.json"), "w") as f:
        json.dump(report, f, indent=1)
    logger.info("Bug report %s from %s (%d picture(s))", rid, user_id, len(files))
    return report


def caption(report: dict) -> str:
    ctx = report.get("context") or {}
    where = ", ".join(f"{k}: {v}" for k, v in ctx.items() if k != "errors" and v)
    errors = ctx.get("errors")
    return (
        f"🐞 Bug report {report['id']}\n"
        f"From: {report['who']}\n\n"
        f"{report['text'] or '(no description)'}\n\n"
        + (f"Where: {where}\n" if where else "")
        + (f"Recent errors: {errors}\n" if errors else "")
    )
