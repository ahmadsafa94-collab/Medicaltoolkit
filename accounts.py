"""
Username/password accounts, created by the admin.

A person logs in once in the mini app; that links the username to their
Telegram account, which then has full access (subscriptions.is_premium
treats a linked account like Premium) in the mini app and the chat alike.
A username is linked to one Telegram account at a time: logging in from a
second one is refused until the admin unlinks it (or its owner logs out).
Everyone not logged in, not Premium and not the admin is a guest: the
limited free tier (see config's FREE_* values).

Each account keeps an activity log: every mini app API call it makes (the
endpoint, status, time taken), its errors with their message, and logins.
The admin sees it, with statistics, in Accounts.

Kinds of account ("access"):
  free   made by its owner on the website, the email confirmed by Google or a code
         (signup.py): guest limits, plus what was left of their free trial,
         kept as the data id's own Premium days; a purchase makes it "full"
  full   created by the admin: its tier's access until its end date
  paid   an older account its owner registered after buying Premium inside
         this bot: access while that payer's Premium days last

Each admin-made account is on a tier (config.TIERS: basic, pro, max) --
accounts from before tiers are on config.DEFAULT_TIER. The tier also sets
how many devices may be signed in at once (see _enforce_devices).

One account, one set of data. Everything an account stores (shelf, notes,
flashcards, patients, history, counters, credit spend) is kept under its
DATA ID: its "web_id" (WEB_ID_BASE + n), given when the account is made
and never changed. Whoever acts for the account -- the linked Telegram
account in the chat or the Mini App, the website, the Android app -- acts
as that id (data_uid), so signing in somewhere else, or from another
Telegram account, shows the same data. The Telegram id itself is used only
for what is about the Telegram person: sending messages, the admin check,
blocking, login bookkeeping. The admin's Telegram id is never mapped.

Storage: STORAGE_DIR/_admin/accounts.json and
STORAGE_DIR/_admin/account_logs/{username}.jsonl. Passwords are kept only as
scrypt hashes.
"""

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from collections import Counter, defaultdict

from config import ADMIN_USER_IDS, ADMIN_WEB_USERNAMES, DEFAULT_TIER, STORAGE_DIR, TIERS

_DIR = os.path.join(STORAGE_DIR, "_admin")
_PATH = os.path.join(_DIR, "accounts.json")
_LOG_DIR = os.path.join(_DIR, "account_logs")
_LOG_MAX_LINES = 5000       # older entries are dropped past this
_LOG_KEEP_LINES = 4000

WEB_ID_BASE = 9_000_000_000_000     # data ids start here: far above any Telegram user id
# Website guests (web_guest.py) get a random id in their own block inside the data-id range: never a Telegram id (so
# never messaged, broadcast or treated as the admin) and never an account's data id (accounts count up from
# WEB_ID_BASE + 1 and skip this block).
GUEST_ID_BASE = 9_800_000_000_000
GUEST_ID_SPAN = 100_000_000_000

USERNAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{2,31}")
MIN_PASSWORD = 6

_lock = threading.RLock()
_by_telegram: dict[int, dict] | None = None   # telegram id / data id -> {username, access, paid_by, ...} (cache of the file)

# Wrong passwords: a Telegram account or a username that keeps failing is
# paused, so a password can't be guessed by trying many.
_FAIL_WINDOW = 15 * 60
_MAX_FAILS_PER_TG = 5
# Per account, from everywhere together: only against guessing spread over many Telegram accounts / addresses. Each
# one is limited on its own (_MAX_FAILS_PER_TG, _MAX_FAILS_PER_CLIENT), so one person typing wrong passwords on
# purpose can't lock the owner out (it took 10 before, 7 Dec 2026); the owner's own linked Telegram account is never
# held by it.
_MAX_FAILS_PER_USER = 100
_fails_tg: dict[int, list[float]] = defaultdict(list)
_fails_user: dict[str, list[float]] = defaultdict(list)


class AccountError(Exception):
    pass


# ---------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------

def _load() -> dict:
    try:
        with open(_PATH) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _new_web_id(data: dict) -> int:
    used = {int(a["web_id"]) for a in data.values() if a.get("web_id")}
    n = WEB_ID_BASE + 1
    # Never an id whose folder exists: a deleted account's data must not
    # turn up in a new account.
    while n in used or os.path.isdir(os.path.join(STORAGE_DIR, str(n))):
        n += 1
    if is_guest_id(n):
        raise AccountError("No account ids left.")
    return n


def _save(data: dict) -> None:
    global _by_telegram
    # Every account has its data id from the first time it is written.
    for acct in data.values():
        if isinstance(acct, dict) and not acct.get("web_id"):
            acct["web_id"] = _new_web_id(data)
    os.makedirs(_DIR, exist_ok=True)
    tmp = f"{_PATH}.{secrets.token_hex(4)}.tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, _PATH)
    _by_telegram = None


def _hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${digest.hex()}"


_DUMMY_HASH = None


def _check_account(password: str, acct: dict | None) -> bool:
    """_check for a possibly missing account: a missing one costs the same time, so timing doesn't reveal usernames."""
    global _DUMMY_HASH
    if acct is None:
        if _DUMMY_HASH is None:
            _DUMMY_HASH = _hash(secrets.token_hex(8))
        _check(password, _DUMMY_HASH)
        return False
    return _check(password, acct.get("password", ""))


def _trim_fails(table: dict, now: float) -> None:
    """Drop stale entries once the table is big: keys are chosen by whoever is guessing."""
    if len(table) > 5000:
        for k in [k for k, v in table.items() if not _recent(v, now)]:
            table.pop(k, None)


def _check(password: str, stored: str) -> bool:
    try:
        _, salt_hex, digest_hex = stored.split("$")
        digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(digest.hex(), digest_hex)
    except Exception:
        return False


def clean_username(raw) -> str:
    name = str(raw or "").strip().lower()
    if not USERNAME_RE.fullmatch(name):
        raise AccountError("A username is 3-32 characters: letters, digits, dot, dash or underscore, starting with a letter or digit.")
    return name


def generate_password() -> str:
    # No look-alike characters (0/O, 1/l/I): it is read off a screen and typed.
    alphabet = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(10))


# ---------------------------------------------------------------------
# Who is logged in
# ---------------------------------------------------------------------

def linked_account(telegram_id: int) -> dict | None:
    """
    {username, access, paid_by, expires_at, tier, data_id, telegram_id} of
    the account (not disabled) this id belongs to -- the Telegram account
    logged in to it, or the account's own data id -- or None.
    """
    global _by_telegram
    with _lock:
        if _by_telegram is None:
            data = _load()
            if any(not a.get("web_id") for a in data.values()):
                _save(data)  # accounts from before data ids get theirs now
            table = {}
            for name, a in data.items():
                if a.get("disabled"):
                    continue
                entry = {"username": name, "access": a.get("access") or "full", "paid_by": a.get("paid_by"),
                         "expires_at": a.get("expires_at"), "tier": a.get("tier"),
                         "data_id": int(a["web_id"]),
                         "telegram_id": int(a["telegram_id"]) if a.get("telegram_id") else None}
                # The account's own data id counts as linked too: that is
                # the id everyone using the account acts as (data_uid).
                for key in ("web_id", "telegram_id"):
                    if a.get(key):
                        table[int(a[key])] = entry
            _by_telegram = table
        return _by_telegram.get(int(telegram_id))


def is_data_id(user_id) -> bool:
    """True for an account's data id (never a Telegram id, never a chat to send to)."""
    try:
        return int(user_id) >= WEB_ID_BASE
    except (TypeError, ValueError):
        return False


def is_guest_id(user_id) -> bool:
    """True for a website guest's id (web_guest.py): not a Telegram id, not an account."""
    try:
        return GUEST_ID_BASE <= int(user_id) < GUEST_ID_BASE + GUEST_ID_SPAN
    except (TypeError, ValueError):
        return False


def data_uid(user_id: int) -> int:
    """
    The id this person's data is stored and counted under: the data id of
    the account their Telegram account is logged in to, else their own id
    (guests, Telegram users with their own Premium). The admin's Telegram
    id is always itself, so admin rights and the admin's own data can never
    move through an account; a data id is already one.
    """
    uid = int(user_id)
    if uid in ADMIN_USER_IDS or uid >= WEB_ID_BASE:
        return uid
    acct = linked_account(uid)
    return int(acct["data_id"]) if acct else uid


def chat_id_for(user_id: int) -> int | None:
    """
    The Telegram chat to message for this id: a Telegram id is its own chat;
    an account's data id is the Telegram account logged in to it, or None
    (the account is only used on the website). Never returns a data id.
    """
    uid = int(user_id)
    if uid < WEB_ID_BASE:
        return uid
    acct = linked_account(uid)
    return acct["telegram_id"] if acct else None


def _current(data: dict, username) -> str:
    """The name an account has now, from this one or one it had before (rename): an old name stays its own, so an order
    placed under it still reaches it. Unknown names come back as they are."""
    name = str(username or "").strip().lower()
    if not name or name in data:
        return name
    return next((n for n, a in data.items() if name in (a.get("old_names") or [])), name)


def current_name(username) -> str:
    return _current(_load(), username)


def account_data_id(username) -> int | None:
    """The data id of an account (disabled or not), or None when there is no such account."""
    with _lock:
        data = _load()
        acct = data.get(_current(data, username))
        if acct is None:
            return None
        if not acct.get("web_id"):
            _save(data)
        return int(acct["web_id"])


def username_for(telegram_id: int) -> str | None:
    acct = linked_account(telegram_id)
    return acct["username"] if acct else None


def _recent(stamps: list[float], now: float) -> list[float]:
    return [t for t in stamps if now - t < _FAIL_WINDOW]


def login(telegram_id: int, username, password) -> str:
    """Check the password and link the account to this Telegram account. Returns the username."""
    now = time.time()
    tg_fails = _fails_tg[telegram_id] = _recent(_fails_tg[telegram_id], now)
    if len(tg_fails) >= _MAX_FAILS_PER_TG:
        raise AccountError("Too many wrong attempts. Try again in 15 minutes.")
    try:
        name = current_name(clean_username(username))
    except AccountError:
        tg_fails.append(now)
        raise AccountError("Wrong username or password.")
    user_fails = _fails_user[name] = _recent(_fails_user[name], now)
    own = (_load().get(name) or {}).get("telegram_id")
    if len(user_fails) >= _MAX_FAILS_PER_USER and not (own and int(own) == int(telegram_id)):
        raise AccountError("Too many wrong attempts on this account. Try again in 15 minutes.")
    with _lock:
        data = _load()
        acct = data.get(name)
        if not _check_account(str(password or ""), acct):
            tg_fails.append(now)
            user_fails.append(now)
            if acct is not None:
                log_event(name, {"kind": "login_failed", "telegram_id": telegram_id})
            raise AccountError("Wrong username or password.")
        if acct.get("disabled"):
            raise AccountError("This account is disabled. Contact the admin.")
        linked = acct.get("telegram_id")
        if linked and int(linked) != int(telegram_id):
            log_event(name, {"kind": "login_refused", "telegram_id": telegram_id, "detail": "linked to another Telegram account"})
            raise AccountError("This account is already in use on another Telegram account. Ask the admin to unlink it.")
        # One account per Telegram account: logging into another moves the link.
        for other_name, other in data.items():
            if other_name != name and other.get("telegram_id") and int(other["telegram_id"]) == int(telegram_id):
                other["telegram_id"] = None
        acct["telegram_id"] = int(telegram_id)
        acct["linked_at"] = now
        acct["last_login"] = now
        _save(data)
    _enforce_devices(name)
    try:
        import data_migration  # lazy: it imports this module
        data_migration.seed_on_login(telegram_id, name)
    except Exception:
        pass
    _fails_tg.pop(telegram_id, None)
    _fails_user.pop(name, None)
    log_event(name, {"kind": "login", "telegram_id": telegram_id})
    return name


def logout(telegram_id: int) -> str | None:
    """Unlink this Telegram account from its account (back to guest)."""
    with _lock:
        data = _load()
        for name, acct in data.items():
            if acct.get("telegram_id") and int(acct["telegram_id"]) == int(telegram_id):
                acct["telegram_id"] = None
                _save(data)
                log_event(name, {"kind": "logout", "telegram_id": telegram_id})
                return name
    return None


# ---------------------------------------------------------------------
# Admin
# ---------------------------------------------------------------------

def list_accounts() -> list[dict]:
    out = []
    for name, a in sorted(_load().items()):
        out.append({
            "username": name,
            "telegram_id": a.get("telegram_id"),
            "disabled": bool(a.get("disabled")),
            "created": a.get("created"),
            "last_login": a.get("last_login"),
            "last_active": a.get("last_active"),
            "note": a.get("note") or "",
            "access": a.get("access") or "full",
            "paid_by": a.get("paid_by"),
            "email": a.get("email"),
            "access_start": a.get("access_start") or a.get("created"),
            "access_days": a.get("access_days"),
            "expires_at": a.get("expires_at"),
            "tier": clean_tier(a.get("tier")),
            "devices": device_limit(name),
            "user_ids": [int(a["web_id"])] if a.get("web_id") else [],
        })
    return out


EMAIL_RE = re.compile(r"[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,24}")
MAX_ACCESS_DAYS = 3650


def clean_email(raw) -> str | None:
    email = str(raw or "").strip()
    if not email:
        return None
    if not EMAIL_RE.fullmatch(email):
        raise AccountError("That email address doesn't look right.")
    return email.lower()


def clean_tier(raw) -> str:
    """A tier name from config.TIERS; anything missing (accounts from before tiers) is DEFAULT_TIER."""
    return raw if raw in TIERS else DEFAULT_TIER


def _checked_tier(raw) -> str:
    if raw in (None, ""):
        return DEFAULT_TIER
    if raw not in TIERS:
        raise AccountError("Choose a plan: " + ", ".join(t["label"] for t in TIERS.values()) + ".")
    return raw


def clean_days(raw) -> int | None:
    """Access length in days, or None for no end date."""
    if raw in (None, "", 0, "0", "unlimited"):
        return None
    try:
        days = int(raw)
    except (TypeError, ValueError):
        raise AccountError("Choose how long the access lasts.")
    if not 1 <= days <= MAX_ACCESS_DAYS:
        raise AccountError(f"Access can last 1 to {MAX_ACCESS_DAYS} days (or no end date).")
    return days


def create_account(username, password: str | None = None, note: str = "", email=None, days=None,
                   tier=None) -> tuple[str, str]:
    """
    Returns (username, password): the password is shown to the admin once,
    then only its hash is kept. `days`: how long the access lasts from now
    (None = no end date). `tier`: basic, pro or max (default DEFAULT_TIER).
    """
    name = clean_username(username)
    tier = _checked_tier(tier)
    password = password or generate_password()
    if len(password) < MIN_PASSWORD:
        raise AccountError(f"A password needs at least {MIN_PASSWORD} characters.")
    email = clean_email(email)
    days = clean_days(days)
    now = time.time()
    with _lock:
        data = _load()
        if _current(data, name) in data:
            raise AccountError("That username already exists.")
        if email and any(a.get("email") == email for a in data.values()):
            raise AccountError("Another account already uses that email address. Log in to it, or use another address.")
        data[name] = {"password": _hash(password), "created": now, "telegram_id": None,
                      "disabled": False, "note": str(note or "")[:200], "email": email,
                      "access_start": now, "access_days": days, "tier": tier,
                      "data_merged": now,   # nothing older to merge (data_migration.run_startup)
                      "expires_at": now + days * 86400 if days else None}
        _save(data)
    log_event(name, {"kind": "created", "detail": f"{TIERS[tier]['label']}, " + (f"{days} days" if days else "no end date")})
    return name, password


def check_free_login(username, password, email) -> tuple[str, str]:
    """(username, email) as they'd be kept, when a new free account can have them (create_free_login); else AccountError."""
    email = clean_email(email)
    if not email:
        raise AccountError("Enter your email address.")
    name = clean_username(username)
    if is_admin_account(name) or current_name(name) in _load():
        raise AccountError("That username already exists.")
    check_new_password(password)
    return name, email


def check_new_password(password) -> str:
    """A password someone chooses for themselves; else AccountError."""
    if not isinstance(password, str) or len(password) < 8:
        raise AccountError("Choose a password of 8 characters or more.")
    if len(password) > 128:
        raise AccountError("That password is too long.")
    return password


def account_for_reset(who) -> tuple[str, str]:
    """(username, email) of the account a password reset by email is asked for, by username or email; else AccountError.
    The email is the one on the account, also when it was only typed in the shop: that is where a bought login went."""
    who = str(who or "").strip()
    if not who:
        raise AccountError("Enter your username or email address.")
    name = username_by_email(who) if "@" in who else current_name(who)
    acct = _load().get(name) if name else None
    if not acct:
        raise AccountError("No account has that username or email. Check the spelling, or contact us.")
    if acct.get("disabled"):
        raise AccountError("This account is disabled. Contact the admin.")
    if is_admin_account(name) or not acct.get("email"):
        raise AccountError("This account has no email address we can send a code to. Contact us and we'll help you.")
    return name, acct["email"]


def reset_own_password(username, email, password) -> None:
    """The code sent to `email` was entered: a new password for the account that asked, if the address is still its own."""
    with _lock:
        name, now_email = account_for_reset(username)
        if now_email != email:
            raise AccountError("The email address of this account has changed. Please start again.")
        reset_password(name, check_new_password(password))
        _update(name, lambda a: a.update(own_password=True))      # the order sent again doesn't bring the old one back (shop_create)
        if (_load().get(name) or {}).get("telegram_id"):
            unlink(name)             # Telegram is a device too: whoever used the old password there is out as well


def forget_wrong_tries(username, client: str, telegram_id: int | None = None) -> None:
    """After a reset: the wrong tries that led to it don't lock the person out. A login that works clears the same."""
    _fails_user.pop(username, None)
    _fails_client.pop(client, None)
    _fails_tg.pop(telegram_id, None)


def create_free_login(username, password, email, proven: str = "") -> str:
    """A free account with a username, password and email of the person's own choice (signup.py). The email is required
    (owner, 24 Dec 2026). proven: how its owner showed it is theirs ("email": a code sent to it, "google"), so it also
    signs in by an emailed code or Google ("signup"). Else it is only typed ("email_typed"): it finds no iMD bonus while the
    account is free (promos._account_for) and never signs anyone in. Returns the username."""
    with _lock:
        name, email = check_free_login(username, password, email)
        if proven:
            release_typed_email(email)
        create_account(name, str(password), note=f"Signed up on the website ({proven or 'password'})", email=email, days=1, tier="basic")
        now = time.time()
        mark = {"signup": proven} if proven else {"email_typed": True}
        _update(name, lambda a: a.update(access="free", access_days=0, expires_at=now, **mark))
    return name


def is_admin_account(username) -> bool:
    """Does the admin's own Telegram account use this account, or may it act as the admin on the website?"""
    name = str(username or "").strip().lower()
    tg = (_load().get(name) or {}).get("telegram_id")
    return name in ADMIN_WEB_USERNAMES or bool(tg and int(tg) in ADMIN_USER_IDS)


def set_tier(username, tier) -> str:
    """Move an account to another plan. Signs out devices past the new plan's limit."""
    tier = _checked_tier(tier)
    name = clean_username(username)
    _update(name, lambda a: a.__setitem__("tier", tier))
    log_event(name, {"kind": "tier_changed", "detail": TIERS[tier]["label"]})
    _enforce_devices(name)
    return tier


def set_access(username, days=None, mode: str = "extend") -> dict:
    """
    Change an admin-made account's access: "extend" adds `days` (from its end
    date, or from now if it has ended), "set" makes it `days` from now,
    "unlimited" removes the end date. Returns {expires_at, access_days}.
    """
    now = time.time()

    def apply(a):
        if a.get("access") == "free":
            _first_plan(a, now)            # the admin gives a signed-up account a plan
        if mode == "unlimited":
            a["expires_at"] = None
            a["access_days"] = None
        else:
            d = clean_days(days)
            if d is None:
                raise AccountError("Choose a number of days.")
            if mode == "extend" and a.get("expires_at") and a["expires_at"] > now:
                a["expires_at"] = a["expires_at"] + d * 86400
                a["access_days"] = (a.get("access_days") or 0) + d
            else:
                a["access_start"] = now
                a["expires_at"] = now + d * 86400
                a["access_days"] = d
        return {"expires_at": a.get("expires_at"), "access_days": a.get("access_days")}

    result = _update(username, apply)
    log_event(clean_username(username), {"kind": "access_changed", "detail": mode if mode == "unlimited" else f"{mode} {days} days"})
    return result


# ---------------------------------------------------------------------
# The sales bot (@MedicAccounts_bot): orders applied to accounts
# ---------------------------------------------------------------------
# Each order unit carries a note ("Order #12 unit 3"). A note is applied to
# one account only, once: _admin/shop_notes.json maps it to the account and
# its state ("pending" while a credit pack is being added, then "done"), so
# the same order sent again (a timed-out try, two taps) changes nothing, and
# the same order sent for another username is refused.

_SHOP_NOTES_PATH = os.path.join(_DIR, "shop_notes.json")
_MAX_SHOP_NOTES = 20000


def _load_shop_notes() -> dict:
    try:
        with open(_SHOP_NOTES_PATH) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_shop_notes(notes: dict) -> None:
    os.makedirs(_DIR, exist_ok=True)
    if len(notes) > _MAX_SHOP_NOTES:
        for key in sorted(notes, key=lambda k: notes[k].get("at", 0))[:len(notes) - _MAX_SHOP_NOTES]:
            notes.pop(key, None)
    tmp = f"{_SHOP_NOTES_PATH}.{secrets.token_hex(4)}.tmp"
    with open(tmp, "w") as f:
        json.dump(notes, f)
    os.replace(tmp, _SHOP_NOTES_PATH)


def _shop_note_state(note: str, name: str) -> str | None:
    """None: a new order. "done" / "pending": this order for this account. Raises for another account. Hold _lock."""
    entry = _load_shop_notes().get(note) if note else None
    if not entry:
        return None
    if current_name(entry.get("username")) != name:
        raise AccountError(f"This order was already applied to another account ({entry.get('username')}).")
    return entry.get("state") or "done"


def _set_shop_note(note: str, name: str, state: str | None) -> None:
    """Record (state "pending"/"done") or forget (None) an order. Hold _lock."""
    if not note:
        return
    notes = _load_shop_notes()
    if state is None:
        notes.pop(note, None)
    else:
        notes[note] = {"username": name, "state": state, "at": time.time()}
    _save_shop_notes(notes)


_TIER_ORDER = list(TIERS)


def shop_renew_problem(acct: dict | None, tier: str, days, now: float | None = None) -> str | None:
    """Why this plan can't be bought for this existing account, or None. A purchase for an account never makes it
    worse, whoever buys it: the same plan is added after its end date; another plan while the current one is active
    must be a higher one AND last past the current end date; an ended plan may be followed by any plan."""
    now = time.time() if now is None else now
    if not acct:
        return "There is no Medical Toolkit account with that username."
    if (acct.get("access") or "full") not in ("full", "free"):
        return "That account can't be renewed here."
    if acct.get("disabled"):
        return "That account is disabled."
    if acct.get("expires_at") is None:
        return "That account has no end date, so there is nothing to renew."
    if tier not in TIERS:
        return "Choose a plan: " + ", ".join(t["label"] for t in TIERS.values()) + "."
    current = clean_tier(acct.get("tier"))
    end = acct["expires_at"]
    if end <= now or current == tier:
        return None
    until = time.strftime("%d %b %Y", time.gmtime(end))
    if _TIER_ORDER.index(tier) < _TIER_ORDER.index(current):
        return (f"That account has the {TIERS[current]['label']} plan until {until}. It can't be moved to a lower plan "
                f"while that runs: choose {TIERS[current]['label']} (added after {until}) or a higher plan.")
    d = clean_days(days) or 0
    if now + d * 86400 < end:
        return (f"That account's {TIERS[current]['label']} plan runs until {until}. A {TIERS[tier]['label']} plan "
                "starts now and would end before that: choose a longer one.")
    return None


def email_in_use(email) -> bool:
    email = clean_email(email)
    return bool(email) and any(a.get("email") == email for a in _load().values())


def _typed_only(a: dict) -> bool:
    """A free account whose email was only typed at sign-up (create_free_login), so it may be someone else's."""
    return a.get("access") == "free" and bool(a.get("email_typed"))


def email_held(email) -> bool:
    """Is this address taken for someone buying a new account? Not by a free account it was only typed on."""
    email = clean_email(email)
    return bool(email) and any(a.get("email") == email and not _typed_only(a) for a in _load().values())


def release_typed_email(email) -> None:
    """The address goes to someone who proved it or buys with it: a free account it was only typed on loses it (its
    username and password work as before)."""
    email = clean_email(email)
    if not email:
        return
    with _lock:
        data = _load()
        names = [n for n, a in data.items() if a.get("email") == email and _typed_only(a)]
        for n in names:
            data[n]["email"] = None
            data[n].pop("email_typed", None)
        if names:
            _save(data)
    for n in names:
        log_event(n, {"kind": "email_changed", "detail": "the address went to its owner's account"})


def _first_plan(a: dict, now: float) -> None:
    """A free account gets its first plan. What it used before isn't charged to the plan's credits: spending is counted
    by whole days, so today's use so far is kept to be taken off (subscriptions._status_for)."""
    import cost_ledger
    a["access"] = "full"
    a["spend_from"] = now
    a["spend_before"] = cost_ledger.spend_between([a.get("web_id"), a.get("telegram_id")], now)


def username_by_email(email) -> str | None:
    """The account (not disabled) with this email, or None (🎁 promos.py: a website-only customer's iMD bonus)."""
    try:
        email = clean_email(email)
    except AccountError:
        return None
    if not email:
        return None
    return next((name for name, a in _load().items() if a.get("email") == email and not a.get("disabled")), None)


def free_username_for_email(email) -> str:
    """A username not taken yet, made from an email's name part (🎁 promos.py: a website customer's bonus account):
    "john.doe@x.com" -> "john.doe", or "john.doe2", "john.doe3"... when taken."""
    local = str(email or "").split("@", 1)[0].lower()
    base = re.sub(r"[^a-z0-9._-]", "", local).lstrip("._-")[:28] or "member"
    if len(base) < 3:
        base = (base + "member")[:8]
    data = _load()
    taken = set(data).union(*(a.get("old_names") or [] for a in data.values()))
    if base not in taken:
        return base
    n = 2
    while f"{base}{n}" in taken:
        n += 1
    return f"{base}{n}"


def shop_create(username, password: str, email, tier, days, note: str = "") -> dict:
    """A new account a customer bought in the sales bot. The same order sent again answers as before (the password
    becomes the one sent: it's what the customer is given). Returns {username, tier, expires_at, again}."""
    note = str(note or "")[:200]
    name = clean_username(username)
    if tier not in TIERS:
        raise AccountError("Choose a plan: " + ", ".join(t["label"] for t in TIERS.values()) + ".")
    if clean_days(days) is None:
        raise AccountError("Choose a number of days.")
    with _lock:
        now_called = current_name(name)
        if now_called != name and _load_shop_notes().get(note):
            name = now_called       # the order sent again, after its account got another username
        made = _load().get(name)
        if note and made is not None and made.get("note") == note and not _shop_note_state(note, name):
            _set_shop_note(note, name, "done")      # made by this order; the note wasn't written (a crash)
        if _shop_note_state(note, name):
            acct = _load().get(name)
            if acct is None:
                raise AccountError("That account was deleted.")
            if not acct.get("own_password") and not _check_account(str(password or ""), acct):
                reset_password(name, str(password or ""))
            return {"username": name, "tier": clean_tier(acct.get("tier")), "expires_at": acct.get("expires_at"),
                    "again": True}
        # The email of a free account (signup.py), made after the check before payment: the order isn't refused, the new
        # account just goes without it. A bought email is only typed, never proven, so it can't open that account.
        # One only typed at a free sign-up gives way instead: the address goes to the account bought with it.
        if name not in _load():
            release_typed_email(email)
        mail = clean_email(email)
        if mail and any(a.get("email") == mail and a.get("access") == "free" for a in _load().values()):
            email = None
        create_account(name, password, note, email, days, tier)
        _set_shop_note(note, name, "done")
        acct = _load().get(name) or {}
    return {"username": name, "tier": tier, "expires_at": acct.get("expires_at"), "again": False}


def shop_renew(username, tier, days, note: str = "") -> dict:
    """
    A plan bought in the sales bot for an account that exists (shop_renew_problem says which are allowed): the same
    plan adds `days` after its end date; a higher plan (or any plan once the old one has ended) starts now and lasts
    `days`. `note` names the order: the same note again changes nothing. Returns {tier, expires_at, changed}.
    """
    if tier not in TIERS:
        raise AccountError("Choose a plan: " + ", ".join(t["label"] for t in TIERS.values()) + ".")
    d = clean_days(days)
    if d is None:
        raise AccountError("Choose a number of days.")
    note = str(note or "")[:200]
    with _lock:
        name = current_name(clean_username(username))
        a = _load().get(name) or {}
        if _shop_note_state(note, name) or (note and note in (a.get("shop_orders") or [])):
            _set_shop_note(note, name, "done")
            return {"tier": clean_tier(a.get("tier")), "expires_at": a.get("expires_at"), "changed": False}
        now = time.time()

        def apply(a):
            problem = shop_renew_problem(a, tier, d, now)
            if problem:
                raise AccountError(problem)
            if clean_tier(a.get("tier")) == tier and a["expires_at"] > now:
                a["expires_at"] = a["expires_at"] + d * 86400
                a["access_days"] = (a.get("access_days") or 0) + d
            else:
                a["access_start"] = now
                a["expires_at"] = now + d * 86400
                a["access_days"] = d
            a["tier"] = tier
            if a.get("access") == "free":        # a signed-up account's first plan
                _first_plan(a, now)
            if note:
                a["shop_orders"] = ((a.get("shop_orders") or []) + [note])[-SHOP_ORDERS_KEPT:]
            return {"tier": tier, "expires_at": a["expires_at"], "changed": True}

        result = _update(name, apply)
        _set_shop_note(note, name, "done")
    log_event(name, {"kind": "access_changed", "detail": f"sales bot: {TIERS[tier]['label']}, {d} days ({note})"})
    _enforce_devices(name)
    return result


# A credit-pack claim still "pending" after this long was cut off (a restart); it may be claimed again,
# and subscriptions.add_extra_credits skips it if the credits were in fact added (the account's shop_orders).
_PENDING_STALE = 120
SHOP_ORDERS_KEPT = 200


def shop_credits_claim(username, note: str) -> bool:
    """Before a credit pack is added: claims the order for this account. False: it was added before (or is being
    added now). Raises for an unknown or disabled account, or an order applied to another account."""
    note = str(note or "")[:200]
    with _lock:
        name = current_name(clean_username(username))
        a = _load().get(name)
        if a is None:
            raise AccountError("There is no Medical Toolkit account with that username.")
        if a.get("disabled"):
            raise AccountError("That account is disabled.")
        state = _shop_note_state(note, name)
        stale = state == "pending" and time.time() - (_load_shop_notes()[note].get("at") or 0) > _PENDING_STALE
        if state == "done":
            return False
        if state and note in (a.get("shop_orders") or []):    # added, then cut off before "done" was written
            _set_shop_note(note, name, "done")
            return False
        if state and not stale:
            raise AccountError("This order is being applied right now. Try again in a few minutes.")
        _set_shop_note(note, name, "pending")
    return True


def shop_credits_done(username, note: str, added: bool) -> None:
    """After a claimed credit pack: marks it done, or frees the claim when adding failed."""
    note = str(note or "")[:200]
    with _lock:
        _set_shop_note(note, current_name(clean_username(username)), "done" if added else None)


def set_email(username, email) -> None:
    email = clean_email(email)
    name = clean_username(username)
    with _lock:
        data = _load()
        if name not in data:
            raise AccountError("No such account.")
        if email and any(a.get("email") == email for n, a in data.items() if n != name):
            raise AccountError("Another account already uses that email address.")
        if data[name].get("email") != email:
            data[name].pop("email_typed", None)
            data[name].pop("signup", None)      # the new address isn't proven: no Google or email sign-in (signup.py)
        data[name]["email"] = email
        _save(data)


def find_by_password(password: str) -> list[str]:
    """
    The accounts whose password is this one. Passwords are kept only as
    scrypt hashes, so this can't search text: each account's hash is checked
    against the password (about 0.1 s each). Blocking: run in a thread.
    """
    password = str(password or "")
    if not password:
        return []
    return [name for name, a in sorted(_load().items()) if _check(password, a.get("password", ""))]


def account(username) -> dict | None:
    """The stored record (without the password hash), or None."""
    data = _load()
    a = data.get(_current(data, username))
    if a is None:
        return None
    return {k: v for k, v in a.items() if k != "password"}


def account_user_ids(username) -> list[int]:
    """
    The id this account's spending is recorded under: its data id, nothing
    else. A Telegram id is never counted: its spending may belong to another
    account, to its own Premium, or to the admin. (What a Telegram id spent
    before its data moved to the account is carried over once, as an entry
    under the data id -- see data_migration.)
    """
    did = account_data_id(username)
    return [did] if did else []


def _update(username: str, fn) -> dict:
    name = clean_username(username)
    with _lock:
        data = _load()
        acct = data.get(_current(data, name))
        if acct is None:
            raise AccountError("No such account.")
        result = fn(acct) or {}
        _save(data)
    return result


_CREDIT_FIELDS = ("extra_credits", "credits_cycle_start", "shop_orders")


def update_fields(username, fields: dict) -> None:
    """Store credit bookkeeping (subscriptions.py's extra credits and settled credit month) on the account."""
    clean = {k: v for k, v in fields.items() if k in _CREDIT_FIELDS}
    _update(username, lambda a: a.update(clean))


def reset_password(username, password: str | None = None) -> str:
    password = password or generate_password()
    if len(password) < MIN_PASSWORD:
        raise AccountError(f"A password needs at least {MIN_PASSWORD} characters.")
    _update(username, lambda a: a.__setitem__("password", _hash(password)))
    end_web_sessions(username)  # a new password signs out the website and app everywhere
    log_event(clean_username(username), {"kind": "password_reset"})
    return password


def unlink(username) -> None:
    _update(username, lambda a: a.__setitem__("telegram_id", None))
    log_event(clean_username(username), {"kind": "unlinked"})


# --- Changed by the person themselves, in the app's account screen (owner, 24 Dec 2026; signup.change_start) ---
RENAMES_PER_MONTH = 3


def check_rename(username, new) -> str:
    """The new username as it would be kept, when this account may take it; else AccountError."""
    data = _load()
    name, new = _current(data, username), clean_username(new)
    a = data.get(name)
    if a is None or is_admin_account(name):
        raise AccountError("The username of this account can't be changed here.")
    if new == name:
        raise AccountError("That is already your username.")
    if is_admin_account(new) or (_current(data, new) in data and _current(data, new) != name):
        raise AccountError("That username already exists.")
    if sum(1 for t in a.get("renamed") or [] if t > time.time() - 30 * 86400) >= RENAMES_PER_MONTH:
        raise AccountError(f"A username can be changed {RENAMES_PER_MONTH} times in 30 days. Please try again later.")
    return new


def rename(username, new) -> str:
    """Another username for this account. Its data, plan and sign-ins stay (they hang on its data id); the old name is
    kept for it: nobody else can take it, and an order placed under it still arrives (_current)."""
    with _lock:
        new = check_rename(username, new)
        data = _load()
        name = _current(data, username)
        a = data.pop(name)
        a["old_names"] = [n for n in a.get("old_names") or [] if n != new] + [name]
        a["renamed"] = [t for t in a.get("renamed") or [] if t > time.time() - 30 * 86400] + [time.time()]
        data[new] = a
        _save(data)
        with _sessions_lock:
            sessions = _load_sessions()
            for s in sessions.values():
                if s.get("username") == name:
                    s["username"] = new
            _save_sessions(sessions)
    with _log_lock:
        try:
            os.replace(os.path.join(_LOG_DIR, f"{name}.jsonl"), os.path.join(_LOG_DIR, f"{new}.jsonl"))
        except OSError:
            pass
    log_event(new, {"kind": "renamed", "detail": f"was {name}"})
    return new


def check_new_email(username, email) -> str:
    """The address as it would be kept, when this account may take it; else AccountError."""
    a, mail = account(username), clean_email(email)
    if a is None or is_admin_account(current_name(username)):
        raise AccountError("The email address of this account can't be changed here.")
    if not mail:
        raise AccountError("Enter your new email address.")
    if mail == a.get("email"):
        raise AccountError("That is already the email address of your account.")
    if email_held(mail):
        raise AccountError("Another account already uses that email address.")
    return mail


def change_email(username, email) -> str:
    """The new address was proven by a code sent to it (and the change allowed by one to the old address). It now also
    signs in by an emailed code, like an account made that way."""
    with _lock:
        mail = check_new_email(username, email)
        release_typed_email(mail)

        def apply(a):
            a["email"] = mail
            a["signup"] = a.get("signup") or "email"
            a.pop("email_typed", None)
        _update(username, apply)
    log_event(current_name(username), {"kind": "email_changed"})
    return mail


def password_matches(username, password) -> bool:
    data = _load()
    return _check_account(str(password or ""), data.get(_current(data, username)))


def change_password(username, password, keep_token: str | None = None, keep_telegram: int | None = None) -> None:
    """A new password. Signs out every device but the one it was changed on (its website session or Telegram account)."""
    check_new_password(password)
    with _lock:
        name = current_name(username)
        if name not in _load() or is_admin_account(name):
            raise AccountError("The password of this account can't be changed here.")

        def apply(a):
            a["password"] = _hash(password)
            a["own_password"] = True
            if a.get("telegram_id") and int(a["telegram_id"]) != int(keep_telegram or 0):
                a["telegram_id"] = None
        _update(name, apply)
        end_web_sessions(name, keep=_token_hash(keep_token) if keep_token else None)
    log_event(name, {"kind": "password_changed"})


_ORDER_NOTE = re.compile(r"Order #(\d{1,12}) unit (\d{1,12})")


def purchases(username) -> list[dict]:
    """The shop orders applied to this very account, newest first: {order_id, unit, at}. Kept on the account itself, so
    someone who gets a deleted account's username later doesn't see them."""
    a = account(username)
    if a is None:
        return []
    notes, out = _load_shop_notes(), {}
    for note in [a.get("note"), *(a.get("shop_orders") or [])]:
        m = _ORDER_NOTE.fullmatch(str(note or ""))
        if m:
            at = (notes.get(note) or {}).get("at") or (a.get("created") if note == a.get("note") else None)
            out[note] = {"order_id": int(m[1]), "unit": int(m[2]), "at": at}
    return sorted(out.values(), key=lambda p: (p["order_id"], p["unit"]), reverse=True)


def set_disabled(username, disabled: bool) -> None:
    _update(username, lambda a: a.__setitem__("disabled", bool(disabled)))
    log_event(clean_username(username), {"kind": "disabled" if disabled else "enabled"})


def delete_account(username) -> None:
    name = clean_username(username)
    with _lock:
        data = _load()
        gone = data.pop(name, None)
        if gone is None:
            raise AccountError("No such account.")
        _save(data)
    for n in (name, *(gone.get("old_names") or [])):
        end_web_sessions(n)
    try:
        os.remove(os.path.join(_LOG_DIR, f"{name}.jsonl"))
    except OSError:
        pass


# ---------------------------------------------------------------------
# The website and Android app: sign-in sessions
# ---------------------------------------------------------------------
# Outside Telegram there is no signed Telegram identity, so logging in with
# the username and password gives the browser a session token (kept there,
# sent as "Authorization: Bearer <token>"). Only a hash of each token is
# stored. A session acts as the account's user id:
#   * the account's data id (WEB_ID_BASE + n): the same id the linked
#     Telegram account acts as (data_uid), so both see the same data;
#   * the admin's Telegram id, only for an account named in
#     ADMIN_WEB_USERNAMES while the admin's Telegram account is linked to it.

_SESSIONS_PATH = os.path.join(_DIR, "web_sessions.json")
_SESSION_DAYS = 60
_MAX_SESSIONS_PER_ACCOUNT = 10
_MAX_FAILS_PER_CLIENT = 10
_fails_client: dict[str, list[float]] = defaultdict(list)
_sessions_lock = threading.RLock()


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _load_sessions() -> dict:
    try:
        with open(_SESSIONS_PATH) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_sessions(data: dict) -> None:
    os.makedirs(_DIR, exist_ok=True)
    tmp = f"{_SESSIONS_PATH}.{secrets.token_hex(4)}.tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, _SESSIONS_PATH)


def _account_uid(name: str) -> int:
    """The user id the website acts as for this account (see above)."""
    with _lock:
        data = _load()
        acct = data.get(name)
        if acct is None:
            raise AccountError("No such account.")
        # A website login never becomes the admin just because the admin's
        # Telegram account once signed into this account (config.ADMIN_WEB_USERNAMES).
        tg = acct.get("telegram_id")
        if tg and int(tg) in ADMIN_USER_IDS and name in ADMIN_WEB_USERNAMES:
            return int(tg)
        if not acct.get("web_id"):
            _save(data)
        return int(acct["web_id"])


def device_limit(username) -> int:
    """
    Devices this account may have signed in at once: its tier's "devices".
    An account used by the admin's own Telegram account isn't limited
    beyond the plain session cap.
    """
    a = _load().get(str(username or "").strip().lower()) or {}
    if a.get("telegram_id") and int(a["telegram_id"]) in ADMIN_USER_IDS:
        return _MAX_SESSIONS_PER_ACCOUNT
    return int(TIERS[clean_tier(a.get("tier"))].get("devices") or _MAX_SESSIONS_PER_ACCOUNT)


def _enforce_devices(username, keep: str | None = None) -> None:
    """
    Sign out the least recently used devices past the account's limit. The
    linked Telegram account counts as one device (last used: last_active or
    its login); `keep` is a session just made, which always stays.
    """
    name = str(username or "").strip().lower()
    limit = device_limit(name)
    with _lock, _sessions_lock:
        data = _load()
        acct = data.get(name)
        if acct is None:
            return
        sessions = _load_sessions()
        devices = [(v.get("last_used", 0), "web", k) for k, v in sessions.items() if v.get("username") == name]
        if acct.get("telegram_id"):
            devices.append((max(acct.get("last_active") or 0, acct.get("linked_at") or 0), "telegram", None))
        excess = len(devices) - limit
        if excess <= 0:
            return
        dropped_tg = False
        for _, kind, key in sorted(devices, key=lambda d: d[0]):
            if excess <= 0:
                break
            if kind == "web" and key == keep:
                continue
            if kind == "web":
                sessions.pop(key, None)
            else:
                acct["telegram_id"] = None
                dropped_tg = True
            excess -= 1
        _save_sessions(sessions)
        if dropped_tg:
            _save(data)
    if dropped_tg:
        log_event(name, {"kind": "unlinked", "detail": "signed in on another device (plan's device limit)"})


def web_login(username, password, client: str, device: str = "") -> tuple[str, str]:
    """Check the password; returns (session token, username). `client`: the caller's IP, for the attempt limit."""
    now = time.time()
    _trim_fails(_fails_client, now)
    _trim_fails(_fails_user, now)
    client_fails = _fails_client[client] = _recent(_fails_client[client], now)
    if len(client_fails) >= _MAX_FAILS_PER_CLIENT:
        raise AccountError("Too many wrong attempts. Try again in 15 minutes.")
    try:
        name = current_name(clean_username(username))
    except AccountError:
        client_fails.append(now)
        raise AccountError("Wrong username or password.")
    user_fails = _fails_user[name] = _recent(_fails_user[name], now)
    if len(user_fails) >= _MAX_FAILS_PER_USER:
        raise AccountError("Too many wrong attempts on this account. Try again in 15 minutes.")
    with _lock:
        acct = _load().get(name)
        if not _check_account(str(password or ""), acct):
            client_fails.append(now)
            user_fails.append(now)
            if acct is not None:
                log_event(name, {"kind": "login_failed", "detail": "website"})
            raise AccountError("Wrong username or password.")
        if acct.get("disabled"):
            raise AccountError("This account is disabled. Contact the admin.")
    _fails_client.pop(client, None)
    _fails_user.pop(name, None)
    return start_session(name, device), name


def start_session(name: str, device: str = "", detail: str = "website") -> str:
    """A new website session for this account, its owner checked by the caller. Returns the token."""
    now = time.time()
    token = secrets.token_urlsafe(32)
    with _sessions_lock:
        sessions = _load_sessions()
        mine = sorted((v.get("last_used", 0), k) for k, v in sessions.items() if v.get("username") == name)
        for _, old in mine[: max(0, len(mine) - _MAX_SESSIONS_PER_ACCOUNT + 1)]:
            sessions.pop(old, None)  # oldest devices drop off past the limit
        sessions[_token_hash(token)] = {"username": name, "created": now, "last_used": now, "device": str(device or "")[:120]}
        _save_sessions(sessions)
    _enforce_devices(name, keep=_token_hash(token))
    log_event(name, {"kind": "login", "detail": detail})
    return token


def web_session(token: str) -> dict | None:
    """{username, uid} for a valid session token, or None (unknown, expired, or the account disabled/deleted)."""
    if not token or len(token) > 200:
        return None
    key = _token_hash(token)
    now = time.time()
    with _sessions_lock:
        sessions = _load_sessions()
        s = sessions.get(key)
        if s is None:
            return None
        if now - s.get("last_used", s.get("created", 0)) > _SESSION_DAYS * 86400:
            sessions.pop(key, None)
            _save_sessions(sessions)
            return None
        if now - s.get("last_used", 0) > 3600:  # kept fresh without a write per request
            s["last_used"] = now
            _save_sessions(sessions)
    data = _load()
    name = _current(data, s["username"])     # renamed a moment ago
    acct = data.get(name)
    if acct is None or acct.get("disabled"):
        return None
    uid = _account_uid(name)
    # "tg": the Telegram chat that messages for this session go to, if any.
    tg = acct.get("telegram_id")
    return {"username": name, "uid": uid, "tg": int(tg) if tg else None}


def web_logout(token: str) -> None:
    with _sessions_lock:
        sessions = _load_sessions()
        if sessions.pop(_token_hash(token or ""), None) is not None:
            _save_sessions(sessions)


def end_web_sessions(username, keep: str | None = None) -> None:
    """Sign an account out of the website and app on every device (but the session with the token hash `keep`)."""
    name = str(username or "").strip().lower()
    names = {name, *((account(name) or {}).get("old_names") or [])}
    with _sessions_lock:
        sessions = _load_sessions()
        kept = {k: v for k, v in sessions.items() if v.get("username") not in names or k == keep}
        if len(kept) != len(sessions):
            _save_sessions(kept)


# ---------------------------------------------------------------------
# Activity log and statistics
# ---------------------------------------------------------------------

_log_lock = threading.Lock()
_last_active_saved: dict[str, float] = {}

# Requests that run an AI model (and so cost money), by what they are.
AI_ENDPOINTS = [
    (re.compile(r"^/api/ask/multi$"), "Ask your books"),
    (re.compile(r"^/api/books/:id/(ask|qa)"), "Ask a book"),
    (re.compile(r"^/api/drugs/ask$"), "Drug LookUp"),
    (re.compile(r"^/api/drugs/interactions$"), "Interactions"),
    (re.compile(r"^/api/books/:id/explain$"), "Explain"),
    (re.compile(r"^/api/books/:id/summar"), "Summaries"),
    (re.compile(r"^/api/books/:id/quiz"), "Quizzes"),
    (re.compile(r"^/api/books/:id/flashcards"), "Flashcards"),
    (re.compile(r"^/api/books/:id/chapters$"), "Chapter division"),
]

_ID_SEGMENT = re.compile(r"/(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{6,}(?=/|$)")


def endpoint_label(path: str) -> str:
    """/api/books/7f3209c7f6/notes -> /api/books/:id/notes"""
    return _ID_SEGMENT.sub("/:id", path)


def log_event(username: str, event: dict) -> None:
    event = {"ts": round(time.time(), 2), **event}
    path = os.path.join(_LOG_DIR, f"{username}.jsonl")
    with _log_lock:
        os.makedirs(_LOG_DIR, exist_ok=True)
        with open(path, "a") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")
        # Trim now and then (not on every write): keep the newest entries.
        if secrets.randbelow(200) == 0:
            try:
                with open(path) as f:
                    lines = f.readlines()
                if len(lines) > _LOG_MAX_LINES:
                    with open(path, "w") as f:
                        f.writelines(lines[-_LOG_KEEP_LINES:])
            except OSError:
                pass
    # "Last active" on the account, written at most every 5 minutes.
    now = time.time()
    if event.get("kind") == "api" and now - _last_active_saved.get(username, 0) > 300:
        _last_active_saved[username] = now
        try:
            _update(username, lambda a: a.__setitem__("last_active", now))
        except AccountError:
            pass


def log_request(username: str, method: str, path: str, status: int, ms: float, detail: str | None = None) -> None:
    event = {"kind": "api", "m": method, "p": endpoint_label(path), "s": int(status), "ms": int(ms)}
    if detail and status >= 400:
        event["err"] = str(detail)[:300]
    log_event(username, event)


def read_log(username: str, limit: int = 300) -> dict:
    """Recent entries (newest first) and statistics over everything kept."""
    name = clean_username(username)
    path = os.path.join(_LOG_DIR, f"{name}.jsonl")
    events = []
    try:
        with open(path) as f:
            for line in f:
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        pass
    api = [e for e in events if e.get("kind") == "api"]
    now = time.time()
    day = 86400
    errors = [e for e in api if e.get("s", 0) >= 400]
    by_endpoint = Counter(f"{e.get('m')} {e.get('p')}" for e in api)
    ai = Counter()
    for e in api:
        if e.get("s") == 200 and e.get("m") == "POST":
            for pattern, label in AI_ENDPOINTS:
                if pattern.search(e.get("p", "")):
                    ai[label] += 1
                    break
    per_day = Counter(time.strftime("%Y-%m-%d", time.gmtime(e["ts"])) for e in api if now - e["ts"] < 14 * day)
    durations = sorted(e.get("ms", 0) for e in api)
    stats = {
        "requests": len(api),
        "requests_24h": sum(1 for e in api if now - e["ts"] < day),
        "requests_7d": sum(1 for e in api if now - e["ts"] < 7 * day),
        "errors": len(errors),
        "errors_7d": sum(1 for e in errors if now - e["ts"] < 7 * day),
        "server_errors": sum(1 for e in errors if e.get("s", 0) >= 500),
        "median_ms": durations[len(durations) // 2] if durations else None,
        "slowest_ms": durations[-1] if durations else None,
        "ai_calls": dict(ai.most_common()),
        "ai_calls_total": sum(ai.values()),
        "top_endpoints": by_endpoint.most_common(12),
        "per_day": sorted(per_day.items()),
        "logins": sum(1 for e in events if e.get("kind") == "login"),
        "failed_logins": sum(1 for e in events if e.get("kind") in ("login_failed", "login_refused")),
        "since": events[0]["ts"] if events else None,
    }
    return {"events": list(reversed(events[-limit:])), "errors": list(reversed(errors[-50:])), "stats": stats}
