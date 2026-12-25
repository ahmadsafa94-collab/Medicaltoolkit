"""
Plan tracking -- guest limits, the Basic/Pro/Max tiers (config.TIERS) and
every AI-costing feature's quota check sit on top of this. Plans are sold
through the sales bot (config.SALES_BOT_USERNAME), never inside this bot.

Who is on which tier (tier_of): the admin is unlimited; a logged-in account
has the tier the admin gave it; a Telegram user with Premium days (an admin
grant, or an older purchase) has
their premium_tier. Anyone else is a guest (the FREE_* limits). Anything
made before tiers existed is on config.DEFAULT_TIER.

Paid plans use monthly CREDITS (1 credit = config.CREDIT_USD of real AI
cost, read from cost_ledger): config.TIERS[tier]["monthly_credits"] every
credit month, which starts on the day of the month the plan started.
Extra credits from a pack (add_extra_credits) are used after the monthly
ones and don't reset. At 0 left, every metered AI action is refused
(CreditsExhausted) until the next credit month -- see credit_status().
Guests keep the small per-day caps in FREE_LIMITS (and "books" per month).

Storage layout (small per-purpose JSON files, same pattern as library.py):
  STORAGE_DIR/{user_id}/subscription.json   -- one user's plan/usage
  STORAGE_DIR/_admin/users_index.json       -- {user_id: {first_seen, last_seen, username}}
                                                for admin stats/broadcast/lookup, since there's
                                                otherwise no way to enumerate "every user who has
                                                ever talked to this bot" from per-user files alone.

Design notes:
  - Free-tier usage counters (summaries/quizzes/questions) reset automatically
    the first time they're touched on a new UTC day -- no cron job needed,
    see _day_key()/_load(). Monthly counters reset the same way on a new
    calendar month (_month_key).
  - Premium is a plain expiry timestamp (premium_until), extended (not
    replaced) by a renewal/grant that arrives before the current one lapses
    -- see grant_premium(). is_premium() lazily downgrades an expired user
    back to "free" the next time anything checks their status.
"""

import calendar
import datetime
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
    CREDIT_ESTIMATES,
    CREDIT_USD,
    DEFAULT_TIER,
    SALE_DURATIONS,
    SALES_BOT_USERNAME,
    TIER_ORDER,
    TIERS,
    FREE_DAILY_SUMMARIES,
    FREE_DAILY_QUIZZES,
    FREE_DAILY_QUESTIONS,
    FREE_DAILY_BOOK_PROCESSING,
    FREE_DAILY_FLASHCARD_SETS,
    FREE_DAILY_CASES,
    FREE_DAILY_INTERACTIONS,
    FREE_SHELF_BOOKS,
)


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_USER_IDS

logger = logging.getLogger(__name__)

_ADMIN_DIR = os.path.join(STORAGE_DIR, "_admin")
_INDEX_PATH = os.path.join(_ADMIN_DIR, "users_index.json")

# Guest caps. Every cap is per UTC day except MONTHLY_FEATURES and WEEKLY_FEATURES.
FREE_LIMITS = {
    "summaries": FREE_DAILY_SUMMARIES,
    "quizzes": FREE_DAILY_QUIZZES,
    "questions": FREE_DAILY_QUESTIONS,
    "books": FREE_DAILY_BOOK_PROCESSING,
    "flashcards": FREE_DAILY_FLASHCARD_SETS,
    "cases": FREE_DAILY_CASES,
    "interactions": FREE_DAILY_INTERACTIONS,
}
MONTHLY_FEATURES = ("books",)
WEEKLY_FEATURES = ("interactions",)  # weeks start on Monday, UTC
FEATURE_LABELS = {
    "summaries": "AI chapter summaries",
    "quizzes": "quizzes",
    "questions": "Ask-AI questions",
    "books": "book uploads/chapter splits",
    "flashcards": "flashcard sets",
    "interactions": "drug interaction checks",
    "cases": "patient practice cases",
}
# Tier features that are on or off (config.TIERS), as customers read them. Exports (PDF, Anki), highlights, notes and
# bookmarks are free for everyone since 24 Dec 2026 (owner: they use no AI).
TIER_FEATURE_LABELS = {
    "multi_book": "Asking several books at once",
}

SALES_BOT = f"@{SALES_BOT_USERNAME}"

# 🎁 Free Basic days (promos.py): the 3-day trial and the iMD 1-year bonus. A Telegram user's own Premium with one of
# these sources is free time: its credits are capped by the record's promo_credits, a paid grant replaces it, and it
# isn't counted as a paying (premium) user.
PROMO_SOURCES = ("trial", "imd_gift")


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
        weekly = feature in WEEKLY_FEATURES
        when = "this month" if monthly else "this week" if weekly else "today"
        refill = "on the 1st of next month" if monthly else "on Monday" if weekly else "tomorrow"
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


class GuestNetworkLimit(QuotaExceeded):
    """A website guest's network (client address) has used today's guest allowance for it (web_guest.py):
    clearing cookies for a new guest id doesn't give more free AI."""

    def __init__(self, feature: str):
        self.feature = feature
        label = FEATURE_LABELS.get(feature, feature)
        Exception.__init__(
            self,
            f"Guest mode's free {label} for your network are used up for today. Log in to your account or buy a plan "
            f"at {SALES_BOT} to keep going, or come back tomorrow.",
        )


class FeatureNotInPlan(Exception):
    """Raised when the user's tier doesn't include a feature (multi-book)."""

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


def _date_text(ts: float) -> str:
    t = time.gmtime(ts)
    return f"{calendar.month_abbr[t.tm_mon]} {t.tm_mday}"


class CreditsExhausted(QuotaExceeded):
    """A paid plan's credits for this credit month (and any extra credits) are used up: AI pauses until the refill."""

    def __init__(self, tier: str, resets_at: float, refills: bool = True):
        self.feature = "credits"
        self.tier = tier
        self.resets_at = resets_at
        when = (f"They refill on {_date_text(resets_at)}." if refills else
                "Your plan ends before they would refill.")
        Exception.__init__(
            self,
            f"You've used all the credits in your {tier_label(tier)} plan for this month. {when} To keep going now, "
            f"buy an extra credit pack or a plan in {SALES_BOT}. "
            "Calculators, dose lookup and your books still work in the meantime.",
        )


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


def _week_key(ts: float | None = None) -> str:
    """ISO week (Monday start, UTC) -- the reset boundary for WEEKLY_FEATURES."""
    year, week, _ = datetime.datetime.fromtimestamp(ts if ts is not None else time.time(), datetime.timezone.utc).isocalendar()
    return f"{year:04d}-W{week:02d}"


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
        "usage_week": _week_key(),
        "week_usage": {"interactions": 0},
        "premium_tier": None,
        "trial_used": {"ecg": False, "lab": False},
        "language": "English",
        "blocked": False,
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
    stored_week = data.get("usage_week")
    for k, v in default.items():
        data.setdefault(k, v)
    # usage/trial_used are nested dicts -- setdefault above only fills them in
    # wholesale if the WHOLE key was missing (an older record), not if just
    # one sub-field is missing (a newer field added to a still-existing record).
    for k, v in default["usage"].items():
        data["usage"].setdefault(k, v)
    for k, v in default["month_usage"].items():
        data["month_usage"].setdefault(k, v)
    for k, v in default["week_usage"].items():
        data["week_usage"].setdefault(k, v)
    for k, v in default["trial_used"].items():
        data["trial_used"].setdefault(k, v)

    if stored_day != _day_key():
        data["usage_day"] = _day_key()
        data["usage"] = dict(default["usage"])
    if stored_month != _month_key():
        data["usage_month"] = _month_key()
        data["month_usage"] = dict(default["month_usage"])
    if stored_week != _week_key():
        data["usage_week"] = _week_key()
        data["week_usage"] = dict(default["week_usage"])
    data["usage"].pop("books", None)  # books moved to the monthly counter
    return data


def _save(user_id: int, data: dict) -> None:
    path = _sub_path(user_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # A unique temp name per write: two threads saving the same user at
    # once (two worker threads consuming quota units) used to share one ".tmp" path and could replace the real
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
    # ever calls grant_premium() etc. (never the standalone
    # touch_user(), which chat handlers call for its username-capturing
    # side) would be invisible to all_user_ids()-based admin stats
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


def _plan(user_id: int) -> tuple[str | None, tuple | None]:
    """
    (tier, owner) for this user. tier: "admin", a tier from config.TIERS, or
    None for a guest. owner: whose credits this user spends --
    ("account", username) or ("sub", telegram_id) -- or None (admin, guest).

    A username/password account linked to this Telegram account (logged in
    in the mini app) gives its tier and its credits: one the admin made
    until its end date; one its owner registered after an older in-bot
    purchase while the payer's Premium lasts. Otherwise this Telegram
    account's own Premium days, if any.
    """
    if is_admin(user_id):
        return "admin", None
    import accounts  # lazy: keeps the import graph flat
    if accounts.is_guest_id(user_id):
        # a website guest is a guest, except during its 🎁 free trial (promos.start_web_trial): Basic on its own id
        if _own_premium(user_id) and _load(user_id).get("premium_source") == "trial":
            return clean_tier(_load(user_id).get("premium_tier")), ("sub", int(user_id))
        return None, None
    acct = accounts.linked_account(user_id)
    if acct:
        if acct["access"] == "full":
            if not acct.get("expires_at") or acct["expires_at"] > time.time():
                return clean_tier(acct.get("tier")), ("account", acct["username"])
        payer = acct.get("paid_by")
        if payer and _own_premium(int(payer)):
            return clean_tier(_load(int(payer)).get("premium_tier")), ("account", acct["username"])
    if _own_premium(user_id):
        return clean_tier(_load(user_id).get("premium_tier")), ("sub", int(user_id))
    return None, None


def tier_of(user_id: int) -> str | None:
    """"admin", a tier from config.TIERS, or None for a guest. Every quota, shelf and feature check funnels through here."""
    return _plan(user_id)[0]


def is_premium(user_id: int) -> bool:
    """True for anyone on a paid tier (or the admin); False for guests."""
    return tier_of(user_id) is not None


def library_access(user_id: int) -> bool:
    """
    May this user use the specialty library's books (owner, 22 Dec 2026: "Users need to have a plan to use them")?
    The admin and anyone on a plan; not a guest, and not the free trial (their own uploads work as before). The free
    days that come with an iMD purchase (premium_source "imd_gift") count as a plan.
    """
    tier, owner = _plan(user_id)
    if tier is None:
        return False
    return not (owner and owner[0] == "sub" and _load(owner[1]).get("premium_source") == "trial")


def book_access(user_id: int, book_id: str) -> bool:
    """May this user use this specialty book? library_access, and for the free trial the sample book alone."""
    if library_access(user_id):
        return True
    import sample_book  # lazy: keeps the import graph flat
    return book_id == sample_book.BOOK_ID and tier_of(user_id) is not None


LIBRARY_LOCKED = "The specialty books come with a plan: Basic, Pro or Max."


def has_feature(user_id: int, feature: str) -> bool:
    """A tier on/off feature (multi_book). The admin has all; guests none."""
    tier = tier_of(user_id)
    if tier == "admin":
        return True
    return bool(tier in TIERS and TIERS[tier].get(feature))


def require_feature(user_id: int, feature: str) -> None:
    """Raise FeatureNotInPlan unless the user's tier includes `feature`."""
    if not has_feature(user_id, feature):
        _funnel(user_id, "limit")
        raise FeatureNotInPlan(feature, tier_of(user_id))


# ---------------------------------------------------------------------------
# Credits
# ---------------------------------------------------------------------------
# State kept on the owner's record (the account in accounts.json, or the
# Telegram user's subscription.json):
#   extra_credits         credits from packs not yet used (never reset)
#   credits_cycle_start   the credit month last settled: when a new one
#                         begins, whatever the old one used past its
#                         monthly credits is taken from extra_credits.

def _day_in_month(year: int, month: int, day: int) -> float:
    last = calendar.monthrange(year, month)[1]
    return float(calendar.timegm((year, month, min(day, last), 0, 0, 0)))


def credit_month(anchor_ts: float, now: float | None = None) -> tuple[float, float]:
    """
    (start, end) of the credit month containing `now`: months begin at
    00:00 UTC on the anchor's day of the month (the last day, in a month
    too short for it -- a plan from Jan 31 refills on Feb 28).
    """
    now = time.time() if now is None else now
    day = time.gmtime(anchor_ts).tm_mday
    t = time.gmtime(now)
    y, m = t.tm_year, t.tm_mon
    start = _day_in_month(y, m, day)
    if start > now:
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
        start = _day_in_month(y, m, day)
    ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
    return start, _day_in_month(ny, nm, day)


# A plan's last credit month: one that would begin this close to the plan's end
# date doesn't (a 30-day plan bought on the 7th would otherwise refill in its
# last hours on the next 7th); the month before runs on to the end instead.
_LAST_STRETCH = 5 * 86400


def _owner_end(owner: tuple, rec: dict) -> float | None:
    """When this owner's plan ends (None: no end date known)."""
    if owner[0] == "account":
        if (rec.get("access") or "full") == "full":
            return rec.get("expires_at")
        payer = rec.get("paid_by")
        return _load(int(payer)).get("premium_until") if payer else None
    return rec.get("premium_until")


def _plan_month(anchor: float, plan_end: float | None, now: float | None = None) -> tuple[float, float, bool]:
    """(start, end, refills) of the credit month containing `now`, with the plan's end applied: no month begins
    within _LAST_STRETCH of the end, and refills is False when the plan ends before the next month would begin."""
    start, end = credit_month(anchor, now)
    if plan_end and start > anchor and plan_end - start < _LAST_STRETCH:
        start, end = credit_month(anchor, start - 1)[0], plan_end
    refills = not plan_end or plan_end - end >= _LAST_STRETCH
    return start, end, refills


def _owner_record(owner: tuple) -> dict:
    import accounts
    kind, key = owner
    if kind == "account":
        return accounts.account(key) or {}
    return _load(key)


def _owner_update(owner: tuple, fields: dict) -> None:
    import accounts
    kind, key = owner
    if kind == "account":
        accounts.update_fields(key, fields)
    else:
        sub = _load(key)
        sub.update(fields)
        _save(key, sub)


def _owner_ids(owner: tuple) -> list[int]:
    import accounts
    kind, key = owner
    if kind == "account":
        return accounts.account_user_ids(key)
    return [int(key)]


def _owner_anchor(owner: tuple, rec: dict) -> float:
    """When the plan started: its credit months begin on this day of each month."""
    if owner[0] == "account":
        return rec.get("access_start") or rec.get("created") or time.time()
    return rec.get("premium_since") or rec.get("created_at") or time.time()


def _status_for(tier: str, owner: tuple) -> dict:
    """Settle any credit months that ended, then this month's numbers. Caller holds _usage_lock."""
    import cost_ledger
    rec = _owner_record(owner)
    ids = _owner_ids(owner)
    monthly = int(TIERS[tier]["monthly_credits"])
    if owner[0] == "sub" and rec.get("premium_source") in PROMO_SOURCES and rec.get("promo_credits") is not None:
        monthly = min(monthly, int(rec["promo_credits"]))   # 🎁 free Basic days: fewer credits (promos.py)
    anchor = _owner_anchor(owner, rec)
    plan_end = _owner_end(owner, rec)
    start, end, refills = _plan_month(anchor, plan_end)
    extra = float(rec.get("extra_credits") or 0.0)
    # A signed-up account's free use before its first plan isn't charged to the plan (accounts._first_plan).
    paid_from, before = float(rec.get("spend_from") or 0), float(rec.get("spend_before") or 0)

    def spent(first: float, last: float | None = None) -> float:
        usd = cost_ledger.spend_between(ids, max(first, paid_from), last)
        key = cost_ledger.day_key
        counted = paid_from and key(first) <= key(paid_from) and (last is None or key(paid_from) < key(last))
        return max(0.0, usd - before) if counted else usd

    settled = rec.get("credits_cycle_start")
    if settled is None or settled > start:
        _owner_update(owner, {"credits_cycle_start": start})
    elif settled < start:
        # Credit months that ended since the last look: what each used past
        # its monthly credits came out of the extra credits.
        c_start, guard = settled, 0
        while c_start < start and guard < 36:
            c_end = min(credit_month(anchor, c_start)[1], start)
            over = spent(c_start, c_end) / CREDIT_USD - monthly
            if over > 0:
                extra = max(0.0, extra - over)
            c_start, guard = c_end, guard + 1
        _owner_update(owner, {"credits_cycle_start": start, "extra_credits": round(extra, 2)})
    used = spent(start) / CREDIT_USD
    total = monthly + extra
    remaining = max(0.0, total - used)
    return {
        "tier": tier,
        "monthly": monthly,
        "extra": round(extra, 1),
        "total": round(total, 1),
        "used": round(used, 1),
        "remaining": round(remaining, 1),
        "percent": 100 if total <= 0 else min(100, round(used / total * 100)),
        "starts_at": start,
        "resets_at": end,
        "refills": refills,          # False: the plan ends before this month's end, so no refill comes
        "plan_ends_at": plan_end,
        "questions_left": int(remaining // CREDIT_ESTIMATES["question"]),
        "summaries_left": int(remaining // CREDIT_ESTIMATES["summary"]),
    }


def credit_status(user_id: int) -> dict | None:
    """
    This user's credits this credit month: {tier, monthly, extra, total,
    used, remaining, percent, starts_at, resets_at, questions_left,
    summaries_left}. {"unlimited": True} for the admin; None for a guest
    (guests have the daily FREE_LIMITS instead).
    """
    tier, owner = _plan(user_id)
    if tier == "admin":
        return {"unlimited": True}
    if owner is None:
        return None
    with _usage_lock:
        return _status_for(tier, owner)


def account_credit_status(username: str) -> dict | None:
    """The same numbers for an account, by username (the admin's Users tab), whether or not anyone is logged in to it."""
    import accounts
    a = accounts.account(username)
    if not a:
        return None
    if (a.get("access") or "full") == "paid" and a.get("paid_by"):
        tier = clean_tier(_load(int(a["paid_by"])).get("premium_tier"))
    else:
        tier = clean_tier(a.get("tier"))
    with _usage_lock:
        return _status_for(tier, ("account", str(username).strip().lower()))


def credit_bar_text(status: dict) -> list[str]:
    """Lines for the bots: a 10-block bar, credits left, and the refill date."""
    pct = status["percent"]
    filled = min(10, round(pct / 10))
    bar = "▓" * filled + "░" * (10 - filled)
    lines = [f"Credits: {bar} {pct}% used",
             f"  {status['remaining']:g} of {status['total']:g} left"
             + (f" (incl. {status['extra']:g} extra)" if status["extra"] else "")
             + f" -- about {status['questions_left']} questions",
             (f"  Refills to {status['monthly']} on {_date_text(status['resets_at'])}" if status.get("refills", True)
              else f"  No refill before your plan ends on {_date_text(status['plan_ends_at'])}")]
    if status["remaining"] <= 0:
        lines.append("  AI is paused until then -- or buy extra credits from the sales bot."
                     if status.get("refills", True) else
                     "  AI is paused -- buy extra credits or renew your plan from the sales bot.")
    return lines


def add_extra_credits(credits: float, user_id: int | None = None, username: str | None = None,
                      order: str = "") -> float:
    """
    Add (or, negative, take back) extra credits -- a pack bought in the sales
    bot -- on an account (`username`) or a Telegram user's own Premium
    (`user_id`). They're used after the monthly credits and don't reset.
    Returns the new extra balance.
    """
    owner = ("account", str(username).strip().lower()) if username else ("sub", int(user_id))
    with _usage_lock:
        rec = _owner_record(owner)
        if owner[0] == "account" and not rec:
            raise ValueError("No such account.")
        # Settle first, so credits added now aren't charged for an old month's overuse.
        if owner[0] == "account":
            status = account_credit_status(owner[1])
        else:
            tier = clean_tier(rec.get("premium_tier"))
            status = _status_for(tier, owner)
        orders = list(rec.get("shop_orders") or [])
        if order and order in orders:      # this order's credits were added before: not again
            return status["extra"] if status else 0.0
        new = max(0.0, (status["extra"] if status else 0.0) + float(credits))
        fields = {"extra_credits": round(new, 2)}
        if order and owner[0] == "account":
            import accounts
            fields["shop_orders"] = (orders + [order])[-accounts.SHOP_ORDERS_KEPT:]
        _owner_update(owner, fields)
    return new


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
    the clock to now -- a renewal (or another grant landing on top of a
    paid plan) should always add on top, never shorten what they
    already had. Returns the new premium_until timestamp.
    """
    sub = _load(user_id)
    now = time.time()
    active = sub["plan"] == "premium" and sub["premium_until"] and sub["premium_until"] > now
    base = sub["premium_until"] if active else now
    if active and sub.get("premium_source") in PROMO_SOURCES and source not in PROMO_SOURCES:
        # 🎁 a paid plan replaces free days: the trial's are dropped, an iMD bonus's are kept after it; the plan's
        # credit months start now with its full credits.
        base = now + (max(0.0, sub["premium_until"] - now) if sub.get("premium_source") == "imd_gift" else 0.0)
        active = False
    if not active:
        sub["premium_since"] = now  # credit months start on this day of the month
        sub.pop("credits_cycle_start", None)
    if source not in PROMO_SOURCES:
        sub.pop("promo_credits", None)
    sub["plan"] = "premium"
    sub["premium_until"] = base + days * 86400
    sub["premium_source"] = source
    if tier is not None:
        sub["premium_tier"] = clean_tier(tier)
    _save(user_id, sub)
    return sub["premium_until"]


def grant_promo(user_id: int, days: int, source: str, credits: int) -> tuple[str, float | None]:
    """
    🎁 Free Basic days on a Telegram user's own record (promos.py): ("applied", new end) or ("higher_plan", its end)
    when their own Premium is on Pro or Max (nothing is added at a lower tier). On top of Basic days (the trial, a
    bonus or a paid Basic) the days are added after them; free credits add up (at most a Basic month's) and a paid
    Basic keeps its own. Never shortens or lowers anything.
    """
    if source not in PROMO_SOURCES:
        raise ValueError(source)
    with _usage_lock:
        sub = _load(user_id)
        now = time.time()
        active = sub["plan"] == "premium" and sub["premium_until"] and sub["premium_until"] > now
        cap = int(TIERS["basic"]["monthly_credits"])
        if active:
            if clean_tier(sub.get("premium_tier")) != "basic":
                return "higher_plan", sub["premium_until"]
            if sub.get("premium_source") in PROMO_SOURCES:
                sub["promo_credits"] = min(cap, int(sub.get("promo_credits") or 0) + int(credits))
                sub["premium_source"] = source
            sub["premium_until"] = sub["premium_until"] + days * 86400
        else:
            sub.update(plan="premium", premium_since=now, premium_until=now + days * 86400, premium_source=source,
                       premium_tier="basic", promo_credits=min(cap, int(credits)))
            sub.pop("credits_cycle_start", None)
        _save(user_id, sub)
        return "applied", sub["premium_until"]


def carry_trial(user_id: int, until: float, credits: int) -> None:
    """A website guest on its trial made a free account (signup.py): the account's data id gets what is left of it, the
    same end and the credits not used yet."""
    with _usage_lock:
        sub = _load(user_id)
        now = time.time()
        sub.update(plan="premium", premium_since=now, premium_until=until, premium_source="trial", premium_tier="basic",
                   promo_credits=max(0, int(credits)), trial={"started_at": now, "ends_at": until, "web": True, "carried": True})
        sub.pop("credits_cycle_start", None)
        _save(user_id, sub)


def end_trial(user_id: int) -> bool:
    """A paid plan bought elsewhere (an account) replaces the free trial: it ends now (an iMD bonus is left alone: the
    account comes first anyway). True when a running trial was ended."""
    with _usage_lock:
        sub = _load(user_id)
        if sub["plan"] == "premium" and sub.get("premium_source") == "trial":
            sub.update(plan="free", premium_until=None)
            _save(user_id, sub)
            return True
    return False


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

def _funnel(user_id, kind: str) -> None:
    """📊 One funnel step for the admin panel (funnel.py). Never raises."""
    try:
        import funnel
        funnel.record(user_id, kind)
    except Exception:
        logger.exception("funnel: %s not recorded", kind)


def check_and_consume(user_id: int, feature: str) -> None:
    """Take one unit of `feature` (see consume)."""
    consume(user_id, feature, 1)


# Guards every read-modify-write of a usage counter. Quota calls come from
# the event loop AND from worker threads (jobs), so without it two
# concurrent consumes can both read "2 used" and both write "3".
_usage_lock = threading.RLock()


def _bucket(tier: str | None, feature: str) -> str:
    return feature


def limit_for(tier: str | None, feature: str) -> int | None:
    """
    The count cap on `feature`: guests' FREE_LIMITS (per day, or per month
    for MONTHLY_FEATURES). Paid plans have no count caps -- credits limit
    them instead (see consume) -- except patient practice cases, capped per
    day by each plan's daily_cases. The admin has none at all.
    """
    if tier is None:
        return FREE_LIMITS.get(feature, 0)
    if feature == "cases" and tier in TIERS:
        return TIERS[tier].get("daily_cases")
    return None


def _counters(sub: dict, feature: str) -> dict:
    if feature in WEEKLY_FEATURES:
        return sub["week_usage"]
    return sub["month_usage"] if feature in MONTHLY_FEATURES else sub["usage"]


def consume(user_id: int, feature: str, units: int = 1, _probe: bool = False) -> None:
    """
    Check the user may run one more AI action of `feature` and count it.
    Guests: raise QuotaExceeded once today's FREE_LIMITS are used (a
    whole-book summary takes one unit per chapter). Paid plans: raise
    CreditsExhausted once this credit month's credits (and any extra
    credits) are used up -- the action's real cost is charged in credits
    by the cost ledger as it runs. Pair every consume with refund() on the
    failure path, so a failed request doesn't count.
    """
    units = max(1, int(units))
    with _usage_lock:
        tier, owner = _plan(user_id)
        # Interaction checks cost no AI: unlimited and free on every paid plan.
        if owner is not None and feature not in UNMETERED_ON_PLANS:
            status = _status_for(tier, owner)
            if status["remaining"] <= 0:
                _funnel(user_id, "limit")
                raise CreditsExhausted(tier, status["resets_at"], status["refills"])
        feature = _bucket(tier, feature)
        sub = _load(user_id)  # after tier_of(), which may have auto-downgraded and saved
        counters = _counters(sub, feature)
        used = counters.get(feature, 0)
        limit = limit_for(tier, feature)
        if limit is not None and used + units > limit:
            _funnel(user_id, "limit")
            raise QuotaExceeded(feature, needed=units, remaining=max(0, limit - used), tier=tier, limit=limit)
        if tier is None and _is_web_guest(user_id):
            import web_guest  # the guest allowance is also counted per network, see web_guest.py
            if not web_guest.take_units(feature, units):
                _funnel(user_id, "limit")
                raise GuestNetworkLimit(feature)
        counters[feature] = used + units
        _save(user_id, sub)
    if not _probe:
        _funnel(user_id, "feature")


def _is_web_guest(user_id: int) -> bool:
    """...or a free account (signup.py), which has the same allowance."""
    import accounts
    return accounts.is_guest_id(user_id) or (accounts.linked_account(int(user_id)) or {}).get("access") == "free"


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
            if _is_web_guest(user_id):
                import web_guest
                web_guest.give_back(feature, units)
    except Exception:
        # A refund that fails must not turn the user's original error into
        # a different one -- they already have a failure to read.
        logger.exception("Quota refund failed for user %s (%s x%s)", user_id, feature, units)


class TooManyAtOnce(QuotaExceeded):
    """More AI actions running for this user than MAX_PARALLEL_ACTIONS."""

    def __init__(self):
        self.feature = "parallel"
        Exception.__init__(self, "A few of your requests are still running. Wait for them to finish, then try again.")


# AI actions a user may have running at once. A plan's credits are checked
# before an action and charged as it runs, so without a cap someone with a
# fraction of a credit left could start hundreds at once and run far past
# their plan.
MAX_PARALLEL_ACTIONS = 3
_running: dict[int, int] = {}


def begin_action(user_id: int) -> None:
    """Count one running AI action for the user; pair with end_action(). Raises TooManyAtOnce. The admin isn't limited."""
    with _usage_lock:
        if not is_admin(user_id) and _running.get(user_id, 0) >= MAX_PARALLEL_ACTIONS:
            raise TooManyAtOnce()
        _running[user_id] = _running.get(user_id, 0) + 1


def ai_action(handler):
    """
    For a bot handler that spends credits (an upload, a summary, a question):
    counts it as a running AI action for the sender, like the mini app's
    start_metered_job, so the chat can't start more than MAX_PARALLEL_ACTIONS
    at once either (a plan's credits are checked before and charged after,
    so parallel starts could run past them). The first argument is the
    Message or CallbackQuery.
    """
    import functools

    @functools.wraps(handler)
    async def wrapper(event, *args, **kwargs):
        import accounts  # lazy, like _plan: the account's data id, so the chat and the website share one count
        user_id = accounts.data_uid(event.from_user.id)
        try:
            begin_action(user_id)
        except TooManyAtOnce as e:
            if hasattr(event, "message") and hasattr(event, "answer") and not hasattr(event, "text"):
                await event.answer(str(e), show_alert=True)   # a button tap
            else:
                await event.answer(str(e))
            return None
        try:
            return await handler(event, *args, **kwargs)
        finally:
            end_action(user_id)

    return wrapper


def end_action(user_id: int) -> None:
    with _usage_lock:
        left = _running.get(user_id, 0) - 1
        if left > 0:
            _running[user_id] = left
        else:
            _running.pop(user_id, None)


def check(user_id: int, feature: str, units: int = 1) -> None:
    """Raise what consume() would raise, without counting anything."""
    with _usage_lock:
        consume(user_id, feature, units, _probe=True)
        refund(user_id, feature, units)


def require_credits(user_id: int) -> None:
    """Raise CreditsExhausted when a paid plan has no credits left (guests and the admin pass)."""
    with _usage_lock:
        tier, owner = _plan(user_id)
        if owner is not None:
            status = _status_for(tier, owner)
            if status["remaining"] <= 0:
                raise CreditsExhausted(tier, status["resets_at"], status["refills"])


class metered:
    """
    `with subscriptions.metered(uid, "questions"): ...` -- consumes on
    entry, refunds automatically if the block raises (including a timeout
    or cancellation). Call .keep() never; success is simply not raising.
    """

    def __init__(self, user_id: int, feature: str, units: int = 1):
        self.user_id, self.feature, self.units = user_id, feature, units

    def __enter__(self):
        begin_action(self.user_id)
        try:
            consume(self.user_id, self.feature, self.units)
        except BaseException:
            end_action(self.user_id)
            raise
        return self

    def __exit__(self, exc_type, exc, tb):
        end_action(self.user_id)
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
        _funnel(user_id, "limit")
        raise ShelfLimitReached(current_count, limit=limit, tier=tier)


# Features a paid plan never pays credits for (no AI call behind them).
UNMETERED_ON_PLANS = ("interactions",)

PLAN_FEATURES = ("questions", "summaries", "quizzes", "flashcards", "interactions", "books", "cases")


def usage_summary(user_id: int) -> dict:
    """
    The user's plan and what they've used of it, for 'My Plan' and the
    profile: {tier, label, credits (see credit_status), usage: {feature: n},
    limits: {feature: cap|None} (only guests have caps),
    periods: {feature: "day"|"week"|"month"}, features: {multi_book, ...},
    shelf_limit}.
    """
    tier = tier_of(user_id)
    sub = _load(user_id)
    features = list(PLAN_FEATURES)
    return {
        "tier": tier,
        "label": tier_label(tier),
        "credits": credit_status(user_id),
        "usage": {f: _counters(sub, f).get(f, 0) for f in features},
        "limits": {f: limit_for(tier, f) for f in features},
        "periods": {f: "month" if f in MONTHLY_FEATURES else "week" if f in WEEKLY_FEATURES else "day" for f in features},
        "features": {f: has_feature(user_id, f) for f in TIER_FEATURE_LABELS},
        "shelf_limit": _shelf_limit_for(tier),
    }


def tier_catalog() -> list[dict]:
    """Every tier with its credits, limits and prices, for the plan comparison customers see."""
    return [{"tier": t, **TIERS[t],
             "prices_usd": {str(d): p for d, p in TIERS[t]["prices_usd"].items() if d in SALE_DURATIONS}}
            for t in TIER_ORDER]


# ---------------------------------------------------------------------------
# Admin stats
# ---------------------------------------------------------------------------

# The statistics count from this moment (owner, 8 Dec 2026: "reset the statistics, start them from now"). Users, activity
# and AI cost before it are left out of 📊 Bot-wide stats, 💰 the cost dashboard and the owner's admin panel; nothing is
# deleted. A later reset: write {"since": <unix time>} to STORAGE_DIR/_admin/stats_start.json (or call
# set_stats_start()); that file wins over this default.
STATS_START_DEFAULT = 1796736262.0   # 8 Dec 2026 13:24 UTC


def _stats_start_path() -> str:
    return os.path.join(STORAGE_DIR, "_admin", "stats_start.json")


def stats_start() -> float:
    """Unix time the statistics count from."""
    try:
        with open(_stats_start_path()) as f:
            value = float(json.load(f).get("since"))
        if value > 0:
            return value
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return STATS_START_DEFAULT


def set_stats_start(when: float | None = None) -> float:
    """Restarts the statistics from `when` (default now)."""
    when = float(when if when is not None else time.time())
    path = _stats_start_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump({"since": when}, f)
    return when


def get_bot_stats() -> dict:
    """Rolled-up numbers for the admin panel's 📊 Bot-wide stats view, counted from stats_start(): users first seen
    since then, and activity since then. Premium users is who has premium now (a state, not a count since)."""
    ids = all_user_ids()
    now = time.time()
    start = stats_start()
    premium_count = 0
    for uid in ids:
        sub = _load(uid)
        if sub["plan"] == "premium" and sub["premium_until"] and sub["premium_until"] > now \
                and sub.get("premium_source") not in PROMO_SOURCES:   # 🎁 free Basic days aren't paying users
            premium_count += 1

    idx = _load_index()
    since_7d, since_30d = max(start, now - 7 * 86400), max(start, now - 30 * 86400)
    active_7d = sum(1 for e in idx.values() if isinstance(e, dict) and (e.get("last_seen") or 0) >= since_7d)
    active_30d = sum(1 for e in idx.values() if isinstance(e, dict) and (e.get("last_seen") or 0) >= since_30d)
    new_since = sum(1 for e in idx.values() if isinstance(e, dict) and (e.get("first_seen") or 0) >= start)

    return {
        "total_users": new_since,
        "stats_since": start,
        "premium_users": premium_count,
        "active_7d": active_7d,
        "active_30d": active_30d,
    }


# ---------------------------------------------------------------------------
# What each plan's customers actually cost (admin)
# ---------------------------------------------------------------------------

def plan_cost_report(days: int = 30) -> dict:
    """
    Real AI cost per customer over the last `days`, grouped by the plan each
    customer is on now: {tier: {customers, active, total_usd, avg_usd,
    median_usd, max_usd, avg_monthly_usd, price_usd, credits_usd}} plus
    "guest". A customer is one credit owner (an account with all its ids, or
    a Telegram user's own plan). avg_monthly_usd scales each customer's
    spend to a 30-day month by the days they have been on the plan (at
    least 7, so a day-old customer isn't multiplied by 30).
    """
    import accounts
    import cost_ledger
    spend = cost_ledger.costs_by_user(days)
    ids = set(all_user_ids()) | set(spend)
    for a in accounts.list_accounts():
        ids.update(a["user_ids"])
    owners: dict = {}
    now = time.time()
    for uid in ids:
        try:
            tier, owner = _plan(uid)
        except Exception:
            continue
        if tier == "admin":
            continue
        key = owner if owner is not None else ("guest", uid)
        if key in owners:
            continue
        if owner is not None:
            owner_ids = _owner_ids(owner)
            anchor = _owner_anchor(owner, _owner_record(owner))
            on_plan = max(7.0, min(float(days), (now - anchor) / 86400))
        else:
            owner_ids, on_plan = [uid], float(days)
        usd = sum(spend.get(int(i), 0.0) for i in owner_ids)
        owners[key] = (tier or "guest", usd, usd / on_plan * 30)
    out = {}
    for tier in list(TIER_ORDER) + ["guest"]:
        rows = sorted(v for v in owners.values() if v[0] == tier)
        costs = sorted(r[1] for r in rows)
        n = len(costs)
        out[tier] = {
            "label": tier_label(None if tier == "guest" else tier),
            "customers": n,
            "active": sum(1 for c in costs if c > 0),
            "total_usd": round(sum(costs), 4),
            "avg_usd": round(sum(costs) / n, 4) if n else 0.0,
            "median_usd": round((costs[n // 2] if n % 2 else (costs[n // 2 - 1] + costs[n // 2]) / 2), 4) if n else 0.0,
            "max_usd": round(costs[-1], 4) if n else 0.0,
            "avg_monthly_usd": round(sum(r[2] for r in rows) / n, 4) if n else 0.0,
            "price_usd": TIERS[tier]["prices_usd"].get(30) if tier in TIERS else None,
            "credits_usd": round(TIERS[tier]["monthly_credits"] * CREDIT_USD, 2) if tier in TIERS else None,
        }
    return {"days": days, "plans": out}
