"""
📚 Request a Book: a customer sends a URL from the Book Shelf mini app, an
admin quotes a price in USD, the customer accepts and pays for it in the
sales bot (config.SALES_BOT_USERNAME -- no payments are taken in this bot),
and once it's paid the admin delivers the PDF, which gets added to the customer's own Book
Shelf and sent to their chat so they can download it directly.

Storage: one shared JSON file (STORAGE_DIR/_admin/book_requests.json,
same _admin/ home as admin_log.py's error/report logs and
subscriptions.py's users index) since -- unlike a user's own subscription
or library -- an admin needs to look these up by request_id regardless of
which customer they belong to, and list every pending one.

State machine (request["status"]):
    pending -> quoted -> delivered          (paid in the sales bot)
                  `-> declined
    paid | delivered -> refunded

"paid" (with "charge_id") is how requests paid with Telegram Stars before
payments moved to the sales bot were recorded; such a request becomes
"refunded" when the admin refunds that Stars payment with /refund
(customer_flow.py). A quoted request is delivered once the admin has seen
the payment in the sales bot (/deliverbook).
"""

import json
import logging
import os
import time
import uuid

from config import STORAGE_DIR

logger = logging.getLogger(__name__)

_ADMIN_DIR = os.path.join(STORAGE_DIR, "_admin")
_REQUESTS_PATH = os.path.join(_ADMIN_DIR, "book_requests.json")


def _load() -> dict:
    if not os.path.exists(_REQUESTS_PATH):
        return {}
    try:
        with open(_REQUESTS_PATH) as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}


def _save(requests: dict) -> None:
    os.makedirs(_ADMIN_DIR, exist_ok=True)
    tmp_path = _REQUESTS_PATH + ".tmp"
    with open(tmp_path, "w") as f:
        json.dump(requests, f)
    os.replace(tmp_path, _REQUESTS_PATH)


MAX_REQUESTS_PER_DAY = 5


def count_recent(user_id: int, seconds: int = 86400) -> int:
    """How many requests this user made in the last `seconds` (each one messages every admin)."""
    now = time.time()
    return sum(1 for r in _load().values() if r.get("user_id") == user_id and now - r.get("created_at", 0) < seconds)


def create_request(user_id: int, who: str, url: str, note: str = "") -> dict:
    requests = _load()
    request_id = uuid.uuid4().hex[:8]
    while request_id in requests:  # 8 hex digits can collide; a collision overwrote the older request
        request_id = uuid.uuid4().hex[:8]
    record = {
        "request_id": request_id,
        "user_id": user_id,
        "who": who,
        "url": url,
        "note": note,
        "status": "pending",
        "price_usd": None,
        "stars": None,
        "created_at": time.time(),
        "quoted_at": None,
        "paid_at": None,
        "delivered_at": None,
        "charge_id": None,
    }
    requests[request_id] = record
    _save(requests)
    return record


def get_request(request_id: str) -> dict | None:
    return _load().get(request_id)


def list_pending() -> list[dict]:
    """Requests still awaiting a price quote -- the admin panel's 📚 Book Requests view."""
    return sorted((r for r in _load().values() if r["status"] == "pending"), key=lambda r: r["created_at"])


def _update(request_id: str, **fields) -> dict | None:
    requests = _load()
    record = requests.get(request_id)
    if record is None:
        return None
    record.update(fields)
    _save(requests)
    return record


def set_quote(request_id: str, price_usd: float) -> dict | None:
    return _update(request_id, status="quoted", price_usd=price_usd, quoted_at=time.time())


def set_declined(request_id: str) -> dict | None:
    return _update(request_id, status="declined")


def set_paid(request_id: str, charge_id: str | None = None) -> dict | None:
    return _update(request_id, status="paid", paid_at=time.time(), charge_id=charge_id)


def set_refunded(request_id: str) -> dict | None:
    """
    Kept as its own state (not back to "quoted") so the request can't be
    paid again from the old invoice and /deliverbook refuses it -- both
    check for an exact status.
    """
    return _update(request_id, status="refunded", refunded_at=time.time())


def set_delivered(request_id: str) -> dict | None:
    return _update(request_id, status="delivered", delivered_at=time.time())
