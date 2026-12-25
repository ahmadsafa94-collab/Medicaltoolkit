"""
👤 Guest mode on the website (medicaltoolkit.app without Telegram).

In the Mini App a guest is simply a Telegram user who isn't logged in, counted
under their Telegram id. On the website there is no such id, so "Continue as
guest" asks POST /api/web/guest for an anonymous guest id:

  * The id is random, in its own block (accounts.GUEST_ID_BASE ..
    + GUEST_ID_SPAN): never a Telegram id and never an account's data id, so it
    can't reach anyone's data, be messaged, or be the admin. It gets exactly the
    guest tier (subscriptions._plan returns no plan for it): the same limits and
    the same "isn't available in guest mode" refusals as a Telegram guest, with
    its counters in its own folder like any user.
  * It lives in a signed cookie (HMAC with a key derived from the bot token):
    HttpOnly, Secure, SameSite=Strict, path /api. The cookie only counts on a
    request that also carries the X-Web-Guest: 1 header the app adds, so
    another site can't make a browser act as its guest (a custom header needs a
    CORS preflight this server never grants).

Clearing cookies must not give endless free AI (each guest question is a paid
AI call), so the allowance is also counted per client address
(webapp_api._client_ip: the address the hosting proxy saw), per UTC day:
  * new guest ids: IDS_PER_IP_PER_DAY per address, ALL_IDS_PER_DAY in all, and
    a short burst limit (BURST_PER_MINUTE) on the endpoint;
  * AI use: every web guest's units of a capped feature (questions...) are also counted for their address, up to
    IP_FACTOR x the per-guest limit (a few people on one network, e.g. a
    hospital's Wi-Fi, can still try it).
Addresses are stored only as keyed hashes, and only for today:
STORAGE_DIR/_admin/web_guests.json.
"""

import contextvars
import hashlib
import hmac
import json
import os
import secrets
import threading
import time

import accounts
from config import STORAGE_DIR, TELEGRAM_BOT_TOKEN

COOKIE_NAME = "mtk_guest"
COOKIE_PATH = "/api"
COOKIE_MAX_AGE = 30 * 86400
HEADER = "x-web-guest"

IDS_PER_IP_PER_DAY = 10   # was 3: shared networks (hospitals, phones); trials have their own limit, config.WEB_TRIALS_PER_NETWORK
ALL_IDS_PER_DAY = 3000
BURST_PER_MINUTE = 10
IP_FACTOR = 3

# The client address of the web-guest request being handled (set by webapp_api.require_user); jobs and threads
# started from it see the same value.
current_ip: contextvars.ContextVar = contextvars.ContextVar("web_guest_ip", default=None)

_lock = threading.Lock()
_burst: dict[str, list[float]] = {}


def _path() -> str:
    return os.path.join(STORAGE_DIR, "_admin", "web_guests.json")


def _key() -> bytes:
    return hmac.new(b"MedicalToolkitWebGuest", TELEGRAM_BOT_TOKEN.encode(), hashlib.sha256).digest()


def _sign(payload: str) -> str:
    return hmac.new(_key(), payload.encode(), hashlib.sha256).hexdigest()[:40]


def _ip_key(ip: str) -> str:
    return hmac.new(_key(), b"ip:" + str(ip or "?").encode(), hashlib.sha256).hexdigest()[:24]


def _today() -> str:
    t = time.gmtime()
    return f"{t.tm_year:04d}-{t.tm_mon:02d}-{t.tm_mday:02d}"


# --- the cookie ------------------------------------------------------------

def make_cookie(guest_id: int, now: float | None = None) -> str:
    issued = int(now if now is not None else time.time())
    payload = f"{int(guest_id)}.{issued}"
    return f"{payload}.{_sign(payload)}"


def read_cookie(value) -> int | None:
    """The guest id in a valid, unexpired cookie, else None. Only ever a guest id."""
    if not isinstance(value, str) or len(value) > 120:
        return None
    parts = value.split(".")
    if len(parts) != 3 or not parts[0].isdigit() or not parts[1].isdigit():
        return None
    if not hmac.compare_digest(parts[2], _sign(f"{parts[0]}.{parts[1]}")):
        return None
    issued = int(parts[1])
    if not (0 <= time.time() - issued <= COOKIE_MAX_AGE):
        return None
    gid = int(parts[0])
    return gid if accounts.is_guest_id(gid) else None


def cookie_settings() -> dict:
    """Arguments for Response.set_cookie / delete_cookie."""
    return {"key": COOKIE_NAME, "path": COOKIE_PATH, "secure": True, "httponly": True, "samesite": "strict"}


# --- per-address counts ----------------------------------------------------

def _load() -> dict:
    try:
        with open(_path()) as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        data = {}
    if not isinstance(data, dict) or data.get("day") != _today():
        data = {"day": _today(), "ids": 0, "ips": {}}
    data.setdefault("ips", {})
    return data


def _save(data: dict) -> None:
    os.makedirs(os.path.dirname(_path()), exist_ok=True)
    tmp = f"{_path()}.{secrets.token_hex(4)}.tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, _path())


class TooManyGuests(Exception):
    pass


def new_guest(ip: str) -> int:
    """A new guest id for this address, or TooManyGuests (burst, per-address or overall daily cap)."""
    now = time.monotonic()
    with _lock:
        hits = [t for t in _burst.get(ip, []) if now - t < 60]
        if len(hits) >= BURST_PER_MINUTE:
            raise TooManyGuests("Too many attempts. Please wait a minute and try again.")
        _burst[ip] = hits + [now]
        if len(_burst) > 5000:
            _burst.clear()
        data = _load()
        rec = data["ips"].setdefault(_ip_key(ip), {"ids": 0, "use": {}})
        if rec["ids"] >= IDS_PER_IP_PER_DAY or data.get("ids", 0) >= ALL_IDS_PER_DAY:
            raise TooManyGuests(
                "Guest mode has been started too many times from your network today. Log in to your account or "
                "get a plan to keep going, or try again tomorrow."
            )
        while True:
            gid = accounts.GUEST_ID_BASE + secrets.randbelow(accounts.GUEST_ID_SPAN)
            if not os.path.isdir(os.path.join(STORAGE_DIR, str(gid))):
                break
        rec["ids"] += 1
        data["ids"] = data.get("ids", 0) + 1
        _save(data)
    return gid


def ip_limit(feature: str) -> int | None:
    """None: no cap (a feature that costs nothing, e.g. interaction checks)."""
    from subscriptions import FREE_LIMITS
    limit = FREE_LIMITS.get(feature, 0)
    return None if limit is None else limit * IP_FACTOR


def take_units(feature: str, units: int = 1) -> bool:
    """Count a web guest's AI units for their address; False when the address is out of today's allowance."""
    ip = current_ip.get()
    if ip is None:
        return True  # not a web request (nothing to count it against)
    if ip_limit(feature) is None:
        return True
    with _lock:
        data = _load()
        rec = data["ips"].setdefault(_ip_key(ip), {"ids": 0, "use": {}})
        used = rec["use"].get(feature, 0)
        if used + units > ip_limit(feature):
            return False
        rec["use"][feature] = used + units
        _save(data)
    return True


def give_back(feature: str, units: int = 1) -> None:
    ip = current_ip.get()
    if ip is None:
        return
    with _lock:
        data = _load()
        rec = data["ips"].get(_ip_key(ip))
        if rec and rec["use"].get(feature):
            rec["use"][feature] = max(0, rec["use"][feature] - units)
            _save(data)
