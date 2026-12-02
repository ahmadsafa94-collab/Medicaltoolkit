"""
Plan tracking -- guest limits, the Basic/Pro/Max tiers (config.TIERS) and
every AI-costing feature's quota check sit on top of this. Plans are sold
through the sales bot (config.SALES_BOT_USERNAME), never inside this bot.

Who is on which tier (tier_of): the admin is unlimited; a logged-in account
has the tier the admin gave it; a Telegram user with Premium days (an admin
grant, or a Stars payment from before payments moved to the sales bot) has
their premium_tier. Anyone else is a guest (the FREE_* limits). Anything
made before tiers existed is on config.DEFAULT_TIER.

Limits are per UTC day, except "books" (uploads / chapter divisions), which
is per calendar month. On top of the visible caps, each tier has a hidden
monthly AI budget: past it, answers come from a cheaper model
(answer_model) until the month ends.

Storage layout (small per-purpose JSON files, same pattern as library.py):
  STORAGE_DIR/{user_id}/subscription.json   -- one user's plan/usage
  STORAGE_DIR/_admin/users_index.json       -- {user_id: {first_seen, last_seen, username}}
                                                for admin stats/broadcast/lookup, since there's
                                                otherwise no way to enumerate "every user who has
                                                ever talked to this bot" from per-user files alone.

Design notes:
  - Free-tier usage counters (summaries/quizzes/questions) reset automatically
    the first time they're touched on a new UTC day -- no cron job needed,
    see _day_key()/_load(). (_period_key() still exists, but only to group
    PAYMENTS by calendar month for the revenue stats.)
  - Premium is a plain expiry timestamp (premium_until), extended (not
    replaced) by a renewal/grant that arrives before the current one lapses
    -- see grant_premium(). is_premium() lazily downgrades an expired user
    back to "free" the next time anything checks their status.
"""

import json
import language
import logging
import os
import tempfile
import threading
import time

from config import (
    STORAGE_DIR,
    ADMIN_USER_IDS,
    CLAUDE_MODEL,
    BUDGET_FALLBACK_MODEL,
    DEFAULT_TIER,
    SALES_BOT_USERNAME,
    TIER_ORDER,
    TIERS,
    FREE_DAILY_SUMMARIES,
    FREE_DAILY_QUIZZES,
    FREE_DAILY_QUESTIONS,
    FREE_DAILY_BOOK_PROCESSING,
    FREE_DAILY_FLASHCARD_SETS,
    FREE_SHELF_BOOKS,
    REFERRAL_BONUS_DAYS,
)


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_USER_IDS

logger = logging.getLogger(__name__)

_ADMIN_DIR = os.path.join(STORAGE_DIR, "_admin")
_INDEX_PATH = os.path.join(_ADMIN_DIR, "users_index.json")

# Guest caps. Every cap is per UTC day except MONTHLY_FEATURES.
FREE_LIMITS = {
    "summaries": FREE_DAILY_SUMMARIES,
    "quizzes": FREE_DAILY_QUIZZES,
    "questions": FREE_DAILY_QUESTIONS,
    "books": FREE_DAILY_BOOK_PROCESSING,
    "flashcards": FREE_DAILY_FLASHCARD_SETS,
}
MONTHLY_FEATURES = ("books",)
FEATURE_LABELS = {
    "summaries": "AI chapter summaries",
    "quizzes": "quizzes",
    "questions": "Ask-AI questions",
    "books": "book uploads/chapter splits",
    "flashcards": "flashcard sets",
    "interactions": "drug interaction checks",
}
# Tier features that are on or off (config.TIERS), as customers read them.
TIER_FEATURE_LABELS = {
    "multi_book": "Asking several books at once",
    "lexicomp": "The Lexicomp tab",
    "export": "Exporting (PDF and Anki)",
}

SALES_BOT = f"@{SALES_BOT_USERNAME}"


def tier_label(tier: str | None) -> str:
    if tier == "admin":
        return "Admin"
    return TIERS[tier]["label"] if tier in TIERS else "Guest"


def _upgrade_hint(tier: str | None) -> str:
    """Which plan to buy next, for a limit message."""
    if tier in TIER_ORDER and tier != TIER_ORDER[-1]:
        nxt = TIER_ORDER[TIER_ORDER.index(tier) + 1]
        return f"upgrade to {TIERS[nxt]['label']} at {SALES_BOT}"
    return f"buy a plan at {SALES_BOT}"


class QuotaExceeded(Exception):
    """Raised when a user has hit their plan's cap on an AI-costing feature."""

    def __init__(self, feature: str, needed: int = 1, remaining: int = 0, tier: str | None = None, limit: int | None = None):
        self.feature = feature
        label = FEATURE_LABELS.get(feature, feature)
        monthly = feature in MONTHLY_FEATURES
        when = "this month" if monthly else "today"
        refill = "on the 1st of next month" if monthly else "tomorrow"
        if tier is None:
            limit = FREE_LIMITS.get(feature, 0) if limit is None else limit
            if limit == 0:
                msg = (
                    f"{label[0].upper() + label[1:]} aren't available in guest mode. Log in to your account "
                    f"(profile button > Log in) for full access, or buy an account at {SALES_BOT}."
                )
            elif needed > 1 and remaining > 0:
                msg = (
                    f"That needs {needed} of your free {label} for {when}, and you have {remaining} left. "
                    f"Try a single chapter instead, buy an account at {SALES_BOT}, or come back {refill}."
                )
            else:
                msg = (
                    f"You've used all {limit} guest {label} for {when}. Log in to your account "
                    f"(profile button > Log in) or buy an account at {SALES_BOT} for more, or come back {refill}."
                )
        elif needed > 1 and remaining > 0:
            msg = (
                f"That needs {needed} {label}, and your {tier_label(tier)} plan has {remaining} left for {when}. "
                f"Try a single chapter instead, {_upgrade_hint(tier)}, or come back {refill}."
            )
        else:
            msg = (
                f"You've used all {limit} {label} your {tier_label(tier)} plan includes {when}. "
                f"They refill {refill} -- or {_upgrade_hint(tier)} for more."
            )
        super().__init__(msg)


class FeatureNotInPlan(Exception):
    """Raised when the user's tier doesn't include a feature (multi-book, Lexicomp, export)."""

    def __init__(self, feature: str, tier: str | None):
        self.feature = feature
        what = TIER_FEATURE_LABELS.get(feature, feature)
        plans = [TIERS[t]["label"] for t in TIER_ORDER if TIERS[t].get(feature)]
        included = " and ".join(plans) if plans else "higher"
        if tier is None:
            msg = f"{what} isn't available in guest mode: it comes with the {included} plans ({SALES_BOT})."
        else:
            msg = f"{what} isn't part of the {tier_label(tier)} plan: it comes with {included} -- {_upgrade_hint(tier)}."
        super().__init__(msg)


class ShelfLimitReached(Exception):
    """Raised when a user's 📚 Book Shelf is already at their plan's limit and they try to add another."""

    def __init__(self, current_count: int, limit: int | None = None, tier: str | None = None):
        self.current_count = current_count
        self.limit = FREE_SHELF_BOOKS if limit is None else limit
        if tier is None and self.limit == 0:
            msg = ("Uploading books isn't available in guest mode. Log in to your account (profile button > Log in) "
                   f"or buy an account at {SALES_BOT} to add your own books.")
        elif tier is None:
            msg = (f"Guests can keep {self.limit} books on the shelf, and you have {current_count}. "
                   f"Log in to your account or buy an account at {SALES_BOT} for a bigger shelf.")
        else:
            msg = (f"Your {tier_label(tier)} plan keeps {self.limit} books on the shelf, and you have {current_count}. "
                   f"Delete one to make room, or {_upgrade_hint(tier)}.")
        super().__init__(msg)


# ---------------------------------------------------------------------------
# Per-user record
# ---------------------------------------------------------------------------

def _sub_path(user_id: int) -> str:
    return os.path.join(STORAGE_DIR, str(user_id), "subscription.json")


def _period_key(ts: float | None = None) -> str:
    t = time.gmtime(ts if ts is not None else time.time())
    return f"{t.tm_year:04d}-{t.tm_mon:02d}"


_month_key = _period_key  # the reset boundary for MONTHLY_FEATURES


def _day_key(ts: float | None = None) -> str:
    """UTC calendar day -- the reset boundary for every free-tier cap (see FREE_LIMITS)."""
    t = time.gmtime(ts if ts is not None else time.time())
    return f"{t.tm_year:04d}-{t.tm_mon:02d}-{t.tm_mday:02d}"


def _default_sub(user_id: int) -> dict:
    return {
        "user_id": user_id,
        "plan": "free",
        "premium_until": None,
        "premium_source": None,
        "usage_day": _day_key(),
        "usage": {"summaries": 0, "quizzes": 0, "questions": 0, "flashcards": 0, "interactions": 0},
        "usage_month": _month_key(),
        "month_usage": {"books": 0},
        "premium_tier": None,
        "trial_used": {"ecg": False, "lab": False},
        "language": "English",
        "referred_by": None,
        "referral_credited": False,
        "referral_credits": [],
        "blocked": False,
        "payments": [],
        "created_at": time.time(),
    }


def _load(user_id: int) -> dict:
    path = _sub_path(user_id)
    data = None
    if os.path.exists(path):
        try:
            with open(path) as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError):
            data = None
    if data is None:
        return _default_sub(user_id)

    default = _default_sub(user_id)
    # Read the stored day BEFORE the setdefault loop below, which would
    # otherwise fill a missing usage_day in with TODAY and so convince the
    # reset further down that a stale record is already current. Records
    # written before caps went daily have no usage_day at all, and their
    # old counters must not be charged against today's allowance.
    stored_day = data.get("usage_day")
    stored_month = data.get("usage_month")
    for k, v in default.items():
        data.setdefault(k, v)
    # usage/trial_used are nested dicts -- setdefault above only fills them in
    # wholesale if the WHOLE key was missing (an older record), not if just
    # one sub-field is missing (a newer field added to a still-existing record).
    for k, v in default["usage"].items():
        data["usage"].setdefault(k, v)
    for k, v in default["month_usage"].items():
        data["month_usage"].setdefault(k, v)
    for k, v in default["trial_used"].items():
        data["trial_used"].setdefault(k, v)

    if stored_day != _day_key():
        data["usage_day"] = _day_key()
        data["usage"] = dict(default["usage"])
    if stored_month != _month_key():
        data["usage_month"] = _month_key()
        data["month_usage"] = dict(default["month_usage"])
    data["usage"].pop("books", None)  # books moved to the monthly counter
    return data


def _save(user_id: int, data: dict) -> None:
    path = _sub_path(user_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # A unique temp name per write: two threads saving the same user at
    # once (a worker thread recording a payment while the loop consumes a
    # quota unit) used to share one ".tmp" path and could replace the real
    # file with the other's half-written JSON.
    fd, tmp_path = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".sub-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise
    # Every write to a user's subscription record means the global admin
    # index needs to know they exist too -- otherwise anything that only
    # ever calls record_payment()/grant_premium() etc. (never the standalone
    # touch_user(), which chat handlers call for its username-capturing
    # side) would be invisible to all_user_ids()-based admin stats/revenue
    # scans despite having real, persisted subscription data.
    try:
        _touch_index(user_id)
    except OSError:
        logger.exception("Failed to update the users index for %s (non-fatal)", user_id)


def get_status(user_id: int) -> dict:
    """Full subscription record for this user (creates/returns defaults if they're new)."""
    return _load(user_id)


def clean_tier(tier) -> str:
    """A stored tier name, or DEFAULT_TIER for anything missing or unknown (records from before tiers)."""
    return tier if tier in TIERS else DEFAULT_TIER


def tier_of(user_id: int) -> str | None:
    """
    "admin", a tier from config.TIERS, or None for a guest. Every quota,
    shelf and feature check funnels through here.

    A username/password account linked to this Telegram account (logged in
    in the mini app) gives its tier: one the admin made until its end date;
    one registered after a Stars payment while the payer's Premium lasts
    (which may be a different Telegram account than the one logged in now).
    Otherwise this account's own Premium days, if any.
    """
    if is_admin(user_id):
        return "admin"
    import accounts  # lazy: keeps the import graph flat
    acct = accounts.linked_account(user_id)
    if acct:
        if acct["access"] == "full":
            if not acct.get("expires_at") or acct["expires_at"] > time.time():
                return clean_tier(acct.get("tier"))
        payer = acct.get("paid_by")
        if payer and int(payer) != int(user_id) and _own_premium(int(payer)):
            return clean_tier(_load(int(payer)).get("premium_tier"))
    if _own_premium(user_id):
        return clean_tier(_load(user_id).get("premium_tier"))
    return None


def is_premium(user_id: int) -> bool:
    """True for anyone on a paid tier (or the admin); False for guests."""
    return tier_of(user_id) is not None


def has_feature(user_id: int, feature: str) -> bool:
    """A tier on/off feature (multi_book, lexicomp, export). The admin has all; guests none."""
    tier = tier_of(user_id)
    if tier == "admin":
        return True
    return bool(tier in TIERS and TIERS[tier].get(feature))


def require_feature(user_id: int, feature: str) -> None:
    """Raise FeatureNotInPlan unless the user's tier includes `feature`."""
    if not has_feature(user_id, feature):
        raise FeatureNotInPlan(feature, tier_of(user_id))


def _spend_ids(user_id: int) -> list[int]:
    """Every user id whose AI spend counts toward this user's budget: the whole account (Telegram + website)."""
    import accounts
    username = accounts.username_for(user_id)
    ids = accounts.account_user_ids(username) if username else []
    return list({int(user_id), *ids})


def budget_status(user_id: int) -> dict:
    """{budget_usd (None = no budget), spent_usd, over} for this calendar month."""
    import cost_ledger
    tier = tier_of(user_id)
    budget = TIERS[tier].get("monthly_budget_usd") if tier in TIERS else None
    spent = cost_ledger.month_spend(_spend_ids(user_id))
    return {"budget_usd": budget, "spent_usd": spent, "over": budget is not None and spent >= budget}


def answer_model() -> str:
    """
    The Claude model for an answer made for the current user
    (cost_ledger.current_user): the main model, or BUDGET_FALLBACK_MODEL
    once their tier's monthly budget is used up. Never raises -- a failed
    check just answers with the main model.
    """
    import cost_ledger
    uid = cost_ledger.current_user.get()
    if uid is None:
        return CLAUDE_MODEL
    try:
        return BUDGET_FALLBACK_MODEL if budget_status(int(uid))["over"] else CLAUDE_MODEL
    except Exception:
        logger.exception("Budget check failed for user %s (answering with the main model)", uid)
        return CLAUDE_MODEL


def _own_premium(user_id: int) -> bool:
    """This Telegram account's own Premium plan (auto-downgrading an expired one)."""
    sub = _load(user_id)
    if sub["plan"] == "premium" and sub["premium_until"] and sub["premium_until"] > time.time():
        return True
    if sub["plan"] == "premium":
        sub["plan"] = "free"
        sub["premium_until"] = None
        _save(user_id, sub)
    return False


# ---------------------------------------------------------------------------
# Global user index -- powers admin stats/broadcast/lookup
# ---------------------------------------------------------------------------

def _load_index() -> dict:
    if not os.path.exists(_INDEX_PATH):
        return {}
    try:
        with open(_INDEX_PATH) as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}


def _save_index(idx: dict) -> None:
    os.makedirs(_ADMIN_DIR, exist_ok=True)
    tmp_path = _INDEX_PATH + ".tmp"
    with open(tmp_path, "w") as f:
        json.dump(idx, f)
    os.replace(tmp_path, _INDEX_PATH)


def _touch_index(user_id: int, username: str | None = None) -> bool:
    """Returns True if this is the first time the bot has ever seen this user."""
    idx = _load_index()
    key = str(user_id)
    existing = idx.get(key)
    entry = existing or {"first_seen": time.time(), "username": None}
    if username:
        entry["username"] = username
    entry["last_seen"] = time.time()
    idx[key] = entry
    _save_index(idx)
    return existing is None


def touch_user(user_id: int, username: str | None = None) -> bool:
    """
    Record that this user is known to the bot, and (when given) their
    current @username -- call this from entry points where a username is
    actually available (e.g. /start), since _save() above already keeps
    last_seen fresh on every subscription write regardless of username.

    Returns True if this was the user's FIRST ever contact with the bot.
    /start uses that to decide whether a referral deep link counts: the
    index is the only record written for a user who has merely started the
    bot, so it's the one dependable "have we seen you before?" signal.
    """
    return _touch_index(user_id, username)


def all_user_ids() -> list[int]:
    return [int(k) for k in _load_index().keys()]


def find_user_id_by_username(username: str) -> int | None:
    username = username.lstrip("@").lower()
    for uid_str, entry in _load_index().items():
        if (entry.get("username") or "").lower() == username:
            return int(uid_str)
    return None


def get_username(user_id: int) -> str | None:
    """The @username last captured for this user (via touch_user), or None if never seen/not set."""
    return _load_index().get(str(user_id), {}).get("username")


# ---------------------------------------------------------------------------
# Plan management
# ---------------------------------------------------------------------------

def grant_premium(user_id: int, days: int, source: str = "admin", tier: str | None = None) -> float:
    """
    Grant/extend Premium by `days`. If the user already has unexpired
    Premium, this EXTENDS from their current expiry rather than resetting
    the clock to now -- a renewal payment (or a referral bonus landing on
    top of a paid plan) should always add on top, never shorten what they
    already had. Returns the new premium_until timestamp.
    """
    sub = _load(user_id)
    now = time.time()
    base = sub["premium_until"] if (sub["plan"] == "premium" and sub["premium_until"] and sub["premium_until"] > now) else now
    sub["plan"] = "premium"
    sub["premium_until"] = base + days * 86400
    sub["premium_source"] = source
    if tier is not None:
        sub["premium_tier"] = clean_tier(tier)
    _save(user_id, sub)
    return sub["premium_until"]


def set_premium_tier(user_id: int, tier: str) -> None:
    """The tier this Telegram account's own Premium days are on."""
    if tier not in TIERS:
        raise ValueError(f"Unknown tier: {tier}")
    sub = _load(user_id)
    sub["premium_tier"] = tier
    _save(user_id, sub)


def revoke_premium(user_id: int) -> None:
    sub = _load(user_id)
    sub["plan"] = "free"
    sub["premium_until"] = None
    sub["premium_source"] = None
    _save(user_id, sub)


def set_blocked(user_id: int, blocked: bool = True) -> None:
    sub = _load(user_id)
    sub["blocked"] = blocked
    _save(user_id, sub)


def is_blocked(user_id: int) -> bool:
    return _load(user_id).get("blocked", False)


def set_language(user_id: int, language: str) -> None:
    sub = _load(user_id)
    sub["language"] = language
    _save(user_id, sub)


def set_specialty(user_id: int, specialty: str | None) -> None:
    """The user's own specialty (profile): the specialty book lists open on it. None = no preference."""
    sub = _load(user_id)
    sub["specialty"] = specialty or None
    _save(user_id, sub)


def get_specialty(user_id: int) -> str | None:
    return _load(user_id).get("specialty") or None


# Where accounts are sold (the mini app's "Get an account" buttons and the
# limit messages above): the sales bot only.
ACCOUNT_SELLERS = (SALES_BOT_USERNAME,)


def get_language(user_id: int) -> str:
    # Normalized on read so a language later dropped from the offered list
    # resolves to English everywhere at once -- every AI prompt, every
    # translated label -- without a migration over stored records.
    return language.normalize(_load(user_id).get("language"))


# ---------------------------------------------------------------------------
# Quota enforcement -- called by chapter_flow.py/webapp_api.py right before
# an AI-costing action actually runs.
# ---------------------------------------------------------------------------

def check_and_consume(user_id: int, feature: str) -> None:
    """Take one unit of `feature` (see consume)."""
    consume(user_id, feature, 1)


# Guards every read-modify-write of a usage counter. Quota calls come from
# the event loop AND from worker threads (jobs), so without it two
# concurrent consumes can both read "2 used" and both write "3".
_usage_lock = threading.RLock()


def _bucket(tier: str | None, feature: str) -> str:
    # Guests' interaction checks share their "questions" allowance, as before tiers.
    return "questions" if tier is None and feature == "interactions" else feature


def limit_for(tier: str | None, feature: str) -> int | None:
    """The cap on `feature` for this tier (per day, or per month for MONTHLY_FEATURES); None = no cap."""
    if tier == "admin":
        return None
    if tier is None:
        return FREE_LIMITS.get(feature, 0)
    info = TIERS[tier]
    caps = info["monthly"] if feature in MONTHLY_FEATURES else info["daily"]
    return caps.get(feature)


def _counters(sub: dict, feature: str) -> dict:
    return sub["month_usage"] if feature in MONTHLY_FEATURES else sub["usage"]


def consume(user_id: int, feature: str, units: int = 1) -> None:
    """
    Take `units` from the user's allowance for `feature`, or raise
    QuotaExceeded if their plan doesn't have that many left. A whole-book
    summary costs one unit per chapter, not one in total -- it is that many
    AI calls. Pair every consume with refund() on the failure path, so a
    request that fails (timeout, not found, AI error) costs the user nothing.
    Uncapped features are still counted, for the usage panels.
    """
    units = max(1, int(units))
    with _usage_lock:
        tier = tier_of(user_id)
        feature = _bucket(tier, feature)
        sub = _load(user_id)  # after tier_of(), which may have auto-downgraded and saved
        counters = _counters(sub, feature)
        used = counters.get(feature, 0)
        limit = limit_for(tier, feature)
        if limit is not None and used + units > limit:
            raise QuotaExceeded(feature, needed=units, remaining=max(0, limit - used), tier=tier, limit=limit)
        counters[feature] = used + units
        _save(user_id, sub)


def refund(user_id: int, feature: str, units: int = 1) -> None:
    """Give back units taken by consume() for a request that then failed. Never goes below zero."""
    units = max(1, int(units))
    try:
        with _usage_lock:
            feature = _bucket(tier_of(user_id), feature)
            sub = _load(user_id)
            counters = _counters(sub, feature)
            counters[feature] = max(0, counters.get(feature, 0) - units)
            _save(user_id, sub)
    except Exception:
        # A refund that fails must not turn the user's original error into
        # a different one -- they already have a failure to read.
        logger.exception("Quota refund failed for user %s (%s x%s)", user_id, feature, units)


class metered:
    """
    `with subscriptions.metered(uid, "questions"): ...` -- consumes on
    entry, refunds automatically if the block raises (including a timeout
    or cancellation). Call .keep() never; success is simply not raising.
    """

    def __init__(self, user_id: int, feature: str, units: int = 1):
        self.user_id, self.feature, self.units = user_id, feature, units

    def __enter__(self):
        consume(self.user_id, self.feature, self.units)
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None:
            refund(self.user_id, self.feature, self.units)
        return False


# Shelf slots promised to uploads still in progress, per user. The capacity
# check used to run before a minutes-long download+split and the book was
# only added at the end, so five PDFs sent at once all passed a 2-book
# limit. In-process is enough: the bot and the mini app API share one
# process and one event loop.
_pending_shelf: dict[int, int] = {}
_pending_lock = threading.Lock()


class shelf_slot:
    """
    Reserve one shelf slot for an upload: `with subscriptions.shelf_slot(uid,
    current_count):` raises ShelfLimitReached if the shelf plus uploads
    already in flight is full, and releases the reservation on exit
    (the finished book then counts through current_count instead).
    """

    def __init__(self, user_id: int, current_count: int):
        self.user_id, self.current_count = user_id, current_count

    def __enter__(self):
        with _pending_lock:
            pending = _pending_shelf.get(self.user_id, 0)
            check_shelf_capacity(self.user_id, self.current_count + pending)
            _pending_shelf[self.user_id] = pending + 1
        return self

    def __exit__(self, exc_type, exc, tb):
        with _pending_lock:
            left = _pending_shelf.get(self.user_id, 1) - 1
            if left > 0:
                _pending_shelf[self.user_id] = left
            else:
                _pending_shelf.pop(self.user_id, None)
        return False


def _shelf_limit_for(tier: str | None) -> int | None:
    if tier == "admin":
        return None
    if tier is None:
        return FREE_SHELF_BOOKS
    return TIERS[tier].get("shelf_books")


def shelf_limit(user_id: int) -> int | None:
    """How many books this user may keep on the shelf at once; None means unlimited."""
    return _shelf_limit_for(tier_of(user_id))


def check_shelf_capacity(user_id: int, current_count: int) -> None:
    """
    Raise ShelfLimitReached if adding one more book would put the user over
    their plan's shelf size (unlimited plans always pass).

    Takes the count rather than reading it so this module stays free of an
    import of library.py (which would be a cycle risk, and would drag a
    per-user registry read into a module that only deals in plans/usage).
    Callers pass len(library.list_books(user_id)).

    Nothing is consumed or written here -- unlike check_and_consume(), this
    is a standing limit on what's currently stored, re-evaluated from the
    live shelf each time, so deleting a book immediately frees the slot.
    """
    tier = tier_of(user_id)
    limit = _shelf_limit_for(tier)
    if limit is not None and current_count >= limit:
        raise ShelfLimitReached(current_count, limit=limit, tier=tier)


PLAN_FEATURES = ("questions", "summaries", "quizzes", "flashcards", "interactions", "books")


def usage_summary(user_id: int) -> dict:
    """
    The user's plan and what they've used of it, for 'My Plan' and the
    profile: {tier, label, usage: {feature: n}, limits: {feature: cap|None},
    periods: {feature: "day"|"month"}, features: {multi_book, ...},
    shelf_limit}. Guests' interaction checks come out of "questions", so
    they aren't listed separately for a guest.
    """
    tier = tier_of(user_id)
    sub = _load(user_id)
    features = [f for f in PLAN_FEATURES if not (tier is None and f == "interactions")]
    return {
        "tier": tier,
        "label": tier_label(tier),
        "usage": {f: _counters(sub, f).get(f, 0) for f in features},
        "limits": {f: limit_for(tier, f) for f in features},
        "periods": {f: "month" if f in MONTHLY_FEATURES else "day" for f in features},
        "features": {f: has_feature(user_id, f) for f in TIER_FEATURE_LABELS},
        "shelf_limit": _shelf_limit_for(tier),
    }


def tier_catalog() -> list[dict]:
    """Every tier with its limits and prices, for the plan comparison customers see."""
    return [{"tier": t, **{k: v for k, v in TIERS[t].items() if k != "monthly_budget_usd"},
             "prices_usd": {str(d): p for d, p in TIERS[t]["prices_usd"].items()}} for t in TIER_ORDER]


# ---------------------------------------------------------------------------
# Payment history. Plans are sold through the sales bot now; what's here is
# the record of Telegram Stars payments made before that, which the admin
# can still refund (customer_flow.py's /refund).
# ---------------------------------------------------------------------------

def record_payment(user_id: int, stars: int, days: int, source: str = "stars", charge_id: str | None = None) -> None:
    """
    Append a payment to the user's history WITHOUT granting anything or
    checking for duplicates.
    """
    sub = _load(user_id)
    entry = {"stars": stars, "days": days, "source": source, "ts": time.time()}
    if charge_id:
        entry["charge_id"] = charge_id
    sub["payments"].append(entry)
    _save(user_id, sub)


def find_payment(user_id: int, charge_id: str) -> dict | None:
    """
    The payment (not refund) entry recorded for this
    telegram_payment_charge_id, or None. Payments recorded before charge ids
    were stored have no "charge_id" and are never matched.
    """
    if not charge_id:
        return None
    for p in _load(user_id).get("payments", []):
        if p.get("charge_id") == charge_id and p.get("source") != "refund":
            return p
    return None


def record_refund(user_id: int, charge_id: str) -> dict | None:
    """
    Book-keeping for a Stars payment the admin has just refunded through
    Telegram (customer_flow.py's /refund): marks the original payment
    refunded, takes back the Premium days it bought, and appends a refund
    entry with NEGATIVE stars/days so get_revenue_stats() nets it out and
    the 🧾 history shows it.

    Premium is shortened by the refunded days rather than revoked outright
    (revoke_premium()), because the same expiry may also carry other paid
    renewals, referral bonuses or admin grants that this refund didn't
    pay for. If what's left is already in the past, the user drops to free.

    Returns a copy of the original payment entry, or None if no payment
    with that charge id is on file (the refund entry is still written, with
    0 stars, so the refund itself is never lost from the record).
    """
    with _usage_lock:
        sub = _load(user_id)
        original = None
        for p in sub["payments"]:
            if p.get("charge_id") == charge_id and p.get("source") != "refund":
                original = p
                break

        now = time.time()
        stars = days = 0
        if original is not None:
            original["refunded_at"] = now
            stars = original.get("stars", 0)
            days = original.get("days", 0)
            if days > 0 and sub["plan"] == "premium" and sub["premium_until"]:
                new_until = sub["premium_until"] - days * 86400
                if new_until <= now:
                    sub["plan"] = "free"
                    sub["premium_until"] = None
                    sub["premium_source"] = None
                else:
                    sub["premium_until"] = new_until

        sub["payments"].append(
            {
                "stars": -stars,
                "days": -days,
                "source": "refund",
                "charge_id": charge_id,
                "refund_of": original.get("source") if original else None,
                "ts": now,
            }
        )
        # The payment that earned a referral bonus is refunded: both bonuses
        # go too (they used to stay -- two accounts and one refund were 60
        # free days).
        referrer_id = sub.get("referred_by")
        if (
            original is not None and charge_id and sub.get("referral_credit_charge") == charge_id
            and not sub.get("referral_clawed_back")
        ):
            _shorten_premium(sub, REFERRAL_BONUS_DAYS, now)
            sub["referral_clawed_back"] = True
            if referrer_id:
                referrer = _load(referrer_id)
                _shorten_premium(referrer, REFERRAL_BONUS_DAYS, now)
                _save(referrer_id, referrer)
        _save(user_id, sub)
        return dict(original) if original is not None else None


def has_paid_premium(user_id: int) -> bool:
    """A Premium plan bought with Stars and not refunded: what lets a user register their own account."""
    return any(
        p.get("source") == "stars" and (p.get("days") or 0) > 0 and not p.get("refunded_at")
        for p in _load(user_id).get("payments") or []
    )


def has_ever_paid(user_id: int) -> bool:
    return bool(_load(user_id).get("payments"))


# ---------------------------------------------------------------------------
# Referrals
# ---------------------------------------------------------------------------

def get_referral_link_payload(user_id: int) -> str:
    """
    The bot's own Telegram id doubles as its referral code -- no separate
    opaque-code registry needed. bot.py builds the full t.me/<bot>?start=...
    deep link around this payload.
    """
    return f"ref_{user_id}"


def register_referral(new_user_id: int, referrer_id: int) -> bool:
    """
    Called from /start when a brand-new user arrives via a ?start=ref_<id>
    deep link. Only takes effect for a genuinely NEW user -- an existing
    user re-tapping a referral link doesn't retroactively get a referrer,
    and self-referral is rejected. Returns True if the referral was
    recorded.

    The subscription-file check below is NOT sufficient on its own to prove
    a user is new: someone who has only ever tapped /start has no
    subscription file at all (touch_user writes the users index, and it's
    _save that creates the file), so this check alone would let such a user
    be retroactively claimed by whoever's referral link they next tapped --
    miscrediting the referrer and skewing the admin's signup-source split.
    Callers must therefore gate on touch_user()'s "first ever contact"
    return value; this stays as a second line of defense.
    """
    if referrer_id == new_user_id:
        return False
    # Only a real user of this bot can be a referrer: any integer in the link
    # used to be accepted (a never-seen id got Premium and a phantom record,
    # and a group id the bot is in received the credit message).
    if not isinstance(referrer_id, int) or referrer_id <= 0 or referrer_id not in set(all_user_ids()):
        return False
    if os.path.exists(_sub_path(new_user_id)):
        return False
    sub = _default_sub(new_user_id)
    sub["referred_by"] = referrer_id
    _save(new_user_id, sub)
    return True


def maybe_credit_referral(user_id: int, charge_id: str | None = None) -> int | None:
    """
    Call right after a user's FIRST successful Stars payment. If they were
    referred and haven't been credited yet, grants REFERRAL_BONUS_DAYS of
    Premium to BOTH the referrer and this user, on top of whatever plan they
    just bought. Returns the referrer's user_id if a credit was granted,
    else None (not referred, or already credited).

    The credit is also logged onto the REFERRER's own record
    (referral_credits) -- not just applied via grant_premium -- so
    get_referral_stats()/get_referral_leaderboard() have an exact, permanent
    history of who each affiliate actually converted and how many bonus
    days they've earned, independent of whatever REFERRAL_BONUS_DAYS is
    configured to today.
    """
    sub = _load(user_id)
    if sub.get("referral_credited") or not sub.get("referred_by"):
        return None

    referrer_id = sub["referred_by"]
    grant_premium(referrer_id, REFERRAL_BONUS_DAYS, source="referral")
    grant_premium(user_id, REFERRAL_BONUS_DAYS, source="referral")

    referrer_sub = _load(referrer_id)
    referrer_sub.setdefault("referral_credits", []).append(
        {"ts": time.time(), "days": REFERRAL_BONUS_DAYS, "referred_user_id": user_id}
    )
    _save(referrer_id, referrer_sub)

    sub = _load(user_id)
    sub["referral_credited"] = True
    # Remembered so that refunding this payment takes both bonuses back.
    sub["referral_credit_charge"] = charge_id
    _save(user_id, sub)
    return referrer_id


def _shorten_premium(sub: dict, days: int, now: float) -> None:
    if days > 0 and sub.get("plan") == "premium" and sub.get("premium_until"):
        new_until = sub["premium_until"] - days * 86400
        if new_until <= now:
            sub["plan"] = "free"
            sub["premium_until"] = None
            sub["premium_source"] = None
        else:
            sub["premium_until"] = new_until


def get_referral_stats(user_id: int) -> dict:
    """
    Rolled-up numbers for the 🤝 Affiliate Program panel (customer_flow.py's
    handle_referral): how many people signed up via this user's link,
    how many of those went on to convert (first Premium payment, crediting
    the bonus), and the total bonus days earned from referrals so far.
    referred_count scans every user's record the same way get_bot_stats/
    get_revenue_stats already do -- fine at this bot's scale, and keeps this
    consistent with those rather than needing a separate reverse-index.
    """
    referred_count = 0
    for uid in all_user_ids():
        if uid == user_id:
            continue
        if _load(uid).get("referred_by") == user_id:
            referred_count += 1

    credits = _load(user_id).get("referral_credits", [])
    return {
        "referred_count": referred_count,
        "converted_count": len(credits),
        "bonus_days_earned": sum(c.get("days", 0) for c in credits),
    }


def get_referral_leaderboard(limit: int = 10) -> list[dict]:
    """
    Top affiliates by converted referrals, for the admin panel's
    "🤝 Top Referrers" view -- who's actually driving paying signups, not
    just link clicks (referred_count without a conversion is free to fake
    by spamming the link; converted_count means a real Premium purchase
    happened).
    """
    rows = []
    for uid in all_user_ids():
        credits = _load(uid).get("referral_credits", [])
        if not credits:
            continue
        rows.append(
            {
                "user_id": uid,
                "converted_count": len(credits),
                "bonus_days_earned": sum(c.get("days", 0) for c in credits),
            }
        )
    rows.sort(key=lambda r: r["converted_count"], reverse=True)
    return rows[:limit]


# ---------------------------------------------------------------------------
# Admin stats
# ---------------------------------------------------------------------------

def get_bot_stats() -> dict:
    """Rolled-up numbers for the admin panel's 📊 Bot-wide stats view."""
    ids = all_user_ids()
    now = time.time()
    premium_count = 0
    referred_signups = 0
    referral_conversions = 0
    for uid in ids:
        sub = _load(uid)
        if sub["plan"] == "premium" and sub["premium_until"] and sub["premium_until"] > now:
            premium_count += 1
        if sub.get("referred_by"):
            referred_signups += 1
        referral_conversions += len(sub.get("referral_credits", []))

    idx = _load_index()
    active_7d = sum(1 for e in idx.values() if now - e.get("last_seen", 0) <= 7 * 86400)
    active_30d = sum(1 for e in idx.values() if now - e.get("last_seen", 0) <= 30 * 86400)

    return {
        "total_users": len(ids),
        "premium_users": premium_count,
        "active_7d": active_7d,
        "active_30d": active_30d,
        # How each user arrived. There are exactly two routes into the bot:
        # a "?start=ref_<id>" referral deep link (register_referral stamps
        # referred_by), or anything else -- the plain t.me/<bot> link, a
        # search, a forward. So "direct" is the remainder by definition, not
        # a separately-tracked signal, and the two always sum to total_users.
        "referred_signups": referred_signups,
        "direct_signups": len(ids) - referred_signups,
        "referral_conversions": referral_conversions,
    }


def get_revenue_stats(period: str | None = None) -> dict:
    """Stars collected and payment count for one calendar month (default: current)."""
    period = period or _period_key()
    stars_total = 0
    payments_count = 0
    for uid in all_user_ids():
        for p in _load(uid).get("payments", []):
            if _period_key(p["ts"]) == period:
                stars_total += p["stars"]
                payments_count += 1
    return {"period": period, "stars_total": stars_total, "payments_count": payments_count}
