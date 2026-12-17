"""
🎁 Free Basic time (owner, 17 Dec 2026): the 3-day trial and the iMD 1-year bonus. Both are a Telegram user's own Basic
days (subscriptions.grant_promo: premium_source "trial" / "imd_gift", fewer credits), so every Basic feature works and
nothing else in the bot needs to know about them.

The trial (on_visit, from /start and the Mini App's first call of the day):
  * once per Telegram person, at their first use from now on -- existing users too, at their next visit -- unless they
    ever paid: their own Premium ever (premium_since / premium_source / premium_tier set), or a Toolkit account
    linked to them (accounts are only ever made by a purchase or the admin). A trial, a bonus or a refused trial is
    kept on their record ("trial"), so it never comes back.
  * accounts' data ids never get one: on_visit is only for plain Telegram ids.
  * a website guest (web_guest.py; owner, 17 Dec 2026: "include website customers as well") gets the same trial on
    its guest id (on_web_visit, from the app's /api/me), Basic on that id only (subscriptions._plan). A guest is
    anonymous and a new one is a cleared cookie away, so it is also limited by network: one per client network
    (an IPv4 address or an IPv6 /64, kept only as a keyed hash) every WEB_TRIAL_NETWORK_DAYS -- a Telegram trial
    started in the Mini App counts for its network too, so one person can't stack both there -- and at most
    WEB_TRIALS_PER_DAY a day in all. No chat: the start text and, once, the end with the plans come back in /api/me;
    logging in to an account ends it (web_login: web_guest_left).
  * TRIAL_DAYS of Basic with TRIAL_CREDITS credits; the start message, a reminder about a day before the end and the
    end message with the plans (watch_loop, from bot.py). A plan bought during it replaces it
    (subscriptions.end_trial / grant_premium); it never runs over a paid plan (only a non-payer gets one).

The iMD bonus (grant_imd_gift, from the sales bot's POST /api/shop/imd_gift once it delivers an iMD 1 Year unit):
  * one per delivered unit (its key): the same key again changes nothing.
  * a Telegram customer: applied now when the Toolkit knows them, else kept and applied at their first visit
    (on_visit). Basic days (the trial, a bonus, a paid Basic) get IMD_GIFT_DAYS more; a Pro or Max plan gets nothing
    (skipped and logged: never lower days under a higher plan). On an account linked to them (or, for a website-only
    customer, the account with their email): the same rule, through accounts.shop_renew (Basic days added; refused
    while a higher plan runs); an email with no account yet waits until an account with that email is bought.
  * it counts as their trial (no separate trial afterwards).

Storage: STORAGE_DIR/_admin/promos.json: gifts {key: {...}}, pending_tg {tg: [key]}, pending_email {email: [key]},
watch {tg: {kind, ends_at, reminded}} (who gets the reminder / end message), nets {network hash: {at, by}} (the
networks that had a trial in the last WEB_TRIAL_NETWORK_DAYS), web_day {day, n} (today's website trials).
"""

import ipaddress
import json
import logging
import os
import tempfile
import threading
import time

import accounts
import funnel
import subscriptions
from config import (IMD_GIFT_CREDITS, IMD_GIFT_DAYS, SALES_BOT_USERNAME, STORAGE_DIR, TRIAL_CREDITS, TRIAL_DAYS,
                    WEB_TRIAL_NETWORK_DAYS, WEB_TRIALS_PER_DAY)

logger = logging.getLogger(__name__)

TRIAL, GIFT = "trial", "imd_gift"
REMIND_BEFORE = 86400          # the reminder: about a day before the end
WATCH_EVERY = 900              # watch_loop's interval (s)
_lock = threading.RLock()
_seen_today: dict = {}         # tg id -> UTC day on_visit last ran for them (once a day per process is enough)
_cap_logged: dict = {}         # {"day": UTC day} the website trials' daily cap was last logged


def _path() -> str:
    return os.path.join(STORAGE_DIR, "_admin", "promos.json")


def _load() -> dict:
    try:
        with open(_path()) as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    for k in ("gifts", "pending_tg", "pending_email", "watch", "nets", "web_day"):
        if not isinstance(data.get(k), dict):
            data[k] = {}
    return data


def _save(data: dict) -> None:
    path = _path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".promos-", suffix=".tmp")
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def _date(ts: float) -> str:
    t = time.gmtime(ts)
    return f"{t.tm_mday} {time.strftime('%b', t)}"


# ---------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------

def trial_start_text(ends_at: float, web: bool = False) -> str:
    return (f"🎁 You have {TRIAL_DAYS} days of Medical Toolkit Basic free: everything in the Basic plan, with "
            f"{TRIAL_CREDITS} AI credits (about {TRIAL_CREDITS // 2} questions). Things to try:\n"
            "• 📚 Upload your own book (up to 5) and ask it questions\n"
            "• 📝 Make a chapter summary, a quiz or flashcards\n"
            "• 🩺 Practise a patient case\n"
            "• 💊 Ask about a drug or check interactions\n\n"
            f"Your free Basic runs until {_date(ends_at)} (UTC)."
            + ("" if web else " Tap 📚 Book Shelf (the menu button) to open the app."))


def trial_reminder_text(ends_at: float) -> str:
    return (f"⏳ Your free Medical Toolkit Basic ends in about a day ({_date(ends_at)}). Make the most of it -- or keep "
            f"it going with a plan from @{SALES_BOT_USERNAME}.")


def end_text(kind: str) -> str:
    what = (f"Your {TRIAL_DAYS} free days of Medical Toolkit Basic have ended" if kind == TRIAL else
            "Your free Medical Toolkit Basic days from your iMD subscription have ended")
    return f"{what}, so guest limits apply again. To keep everything, choose a plan:"


def gift_applied_text(until: float) -> str:
    return (f"🎁 Your bonus with your iMD subscription is on: Medical Toolkit Basic free until {_date(until)} (UTC). "
            "Tap 📚 Book Shelf (the menu button) to open the app.")


# ---------------------------------------------------------------------------
# Who may have the trial
# ---------------------------------------------------------------------------

def _plain_tg(uid) -> bool:
    try:
        uid = int(uid)
    except (TypeError, ValueError):
        return False
    return 0 < uid < accounts.WEB_ID_BASE and not subscriptions.is_admin(uid)


def _ever_paid(sub: dict) -> bool:
    if sub.get("premium_source") in subscriptions.PROMO_SOURCES:
        return False
    return bool(sub.get("premium_since") or sub.get("premium_source") or sub.get("premium_tier")
                or sub.get("plan") == "premium")


def trial_eligible(tg_id) -> bool:
    if not _plain_tg(tg_id):
        return False
    sub = subscriptions.get_status(int(tg_id))
    if sub.get("trial"):
        return False
    if accounts.linked_account(int(tg_id)):
        _mark_trial(int(tg_id), {"by": "account", "at": time.time()})   # used an account once: never a trial after
        return False
    return not _ever_paid(sub)


def _mark_trial(tg_id: int, info: dict) -> None:
    with subscriptions._usage_lock:
        sub = subscriptions.get_status(tg_id)
        if not sub.get("trial"):
            sub["trial"] = info
            subscriptions._save(tg_id, sub)


def start_trial(tg_id: int, ip: str | None = None) -> float | None:
    """Start the trial if this person may have it. Returns its end, or None. `ip`: the Mini App's client address,
    when it started there (that network then can't also start a website trial)."""
    with _lock:
        if not trial_eligible(tg_id):
            return None
        now = time.time()
        result, until = subscriptions.grant_promo(tg_id, TRIAL_DAYS, TRIAL, TRIAL_CREDITS)
        if result != "applied":
            _mark_trial(tg_id, {"refused": result, "at": now})
            return None
        _mark_trial(tg_id, {"started_at": now, "ends_at": until})
        data = _load()
        data["watch"][str(tg_id)] = {"kind": TRIAL, "ends_at": until, "reminded": False}
        if ip:
            data["nets"][_net_key(ip)] = {"at": now, "by": "tg"}
        _save(data)
    funnel.record(tg_id, "trial")
    logger.info("promo: trial started for %s until %s", tg_id, _date(until))
    return until


# ---------------------------------------------------------------------------
# A visit (first use)
# ---------------------------------------------------------------------------

def _paying_now(tg_id: int) -> bool:
    tier, owner = subscriptions._plan(tg_id)
    if tier is None:
        return False
    if owner and owner[0] == "sub":
        return subscriptions.get_status(tg_id).get("premium_source") not in subscriptions.PROMO_SOURCES
    return True


def on_visit(tg_id, force: bool = False, ip: str | None = None) -> list[str]:
    """A Telegram person opened the bot or the app: the funnel's "started", a waiting iMD bonus applied, the trial
    started. Returns the messages to send them (the caller sends). Cheap after the first call of the day. `ip`: the
    client address when it came from the Mini App."""
    if not _plain_tg(tg_id):
        return []
    tg_id = int(tg_id)
    day = time.strftime("%Y-%m-%d", time.gmtime())
    if not force and _seen_today.get(tg_id) == day:
        return []
    _seen_today[tg_id] = day
    if len(_seen_today) > 200_000:
        _seen_today.clear()
    out = []
    try:
        if not _paying_now(tg_id):
            funnel.record(tg_id, "started")
        for until in _apply_pending_tg(tg_id):
            out.append(gift_applied_text(until))
        until = start_trial(tg_id, ip)
        if until:
            out.append(trial_start_text(until))
    except Exception:
        logger.exception("promo: visit of %s failed", tg_id)
    return out


async def visit_and_tell(bot, tg_id, force: bool = False) -> None:
    """on_visit off the event loop, then its messages in the person's chat (a failure to send is only logged)."""
    import asyncio
    try:
        texts = await asyncio.to_thread(on_visit, tg_id, force)
    except Exception:
        logger.exception("promo: visit of %s failed", tg_id)
        return
    for text in texts:
        try:
            await bot.send_message(chat_id=int(tg_id), text=text)
        except Exception as exc:
            logger.warning("promo: couldn't message %s (%s)", tg_id, exc.__class__.__name__)


def promo_info(user_id) -> dict | None:
    """For the app's banner: {kind, ends_at, days_left} while this Telegram user is on free Basic days (not when an
    account is in use)."""
    if accounts.is_guest_id(user_id):
        pass                                   # a website guest on its trial
    elif not _plain_tg(user_id) or accounts.linked_account(int(user_id)):
        return None
    sub = subscriptions.get_status(int(user_id))
    until = sub.get("premium_until") or 0
    if sub.get("plan") != "premium" or sub.get("premium_source") not in subscriptions.PROMO_SOURCES or until <= time.time():
        return None
    left = until - time.time()
    return {"kind": sub["premium_source"], "ends_at": until, "days_left": max(1, int(-(-left // 86400)))}


# ---------------------------------------------------------------------------
# The website: a guest's trial
# ---------------------------------------------------------------------------

def _net_key(ip) -> str:
    """A keyed hash of the client's network: an IPv4 address, or an IPv6 address's /64 (one home or phone line gets a
    whole /64, so a new address in it is still the same network)."""
    import web_guest
    text = str(ip or "?").strip()
    try:
        addr = ipaddress.ip_address(text)
        if addr.version == 6 and addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        if addr.version == 6:
            text = str(ipaddress.ip_network(f"{addr}/64", strict=False).network_address) + "/64"
        else:
            text = str(addr)
    except ValueError:
        pass
    return "net:" + web_guest._ip_key(text)


def _prune_nets(data: dict, now: float) -> None:
    keep = now - WEB_TRIAL_NETWORK_DAYS * 86400
    for k in [k for k, v in data["nets"].items() if not isinstance(v, dict) or (v.get("at") or 0) < keep]:
        data["nets"].pop(k)


def start_web_trial(guest_id, ip) -> float | None:
    """A website guest's trial, if this guest id never had one, its network had none in the last
    WEB_TRIAL_NETWORK_DAYS and today's WEB_TRIALS_PER_DAY aren't used up. Returns its end, or None."""
    if not accounts.is_guest_id(guest_id) or not ip:
        return None
    gid = int(guest_id)
    with _lock:
        sub = subscriptions.get_status(gid)
        if sub.get("trial") or _ever_paid(sub) or subscriptions.tier_of(gid) is not None:
            return None
        now = time.time()
        data = _load()
        _prune_nets(data, now)
        net = _net_key(ip)
        if net in data["nets"]:
            _mark_trial(gid, {"refused": "network", "at": now})       # this guest id never gets one later either
            logger.info("promo: no website trial for %s (its network had one)", gid)
            return None
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        if data["web_day"].get("day") != day:
            data["web_day"] = {"day": day, "n": 0}
        if data["web_day"]["n"] >= WEB_TRIALS_PER_DAY:
            if _cap_logged.get("day") != day:
                _cap_logged["day"] = day
                logger.warning("promo: today's %s website trials are used up", WEB_TRIALS_PER_DAY)
            return None                                                # not marked: a visit tomorrow may get it
        result, until = subscriptions.grant_promo(gid, TRIAL_DAYS, TRIAL, TRIAL_CREDITS)
        if result != "applied":
            _mark_trial(gid, {"refused": result, "at": now})
            return None
        _mark_trial(gid, {"started_at": now, "ends_at": until, "web": True})
        data["nets"][net] = {"at": now, "by": "web"}
        data["web_day"]["n"] += 1
        _save(data)
    funnel.record(gid, "trial")
    logger.info("promo: website trial started for guest %s until %s", gid, _date(until))
    return until


def on_web_visit(guest_id, ip) -> dict:
    """A website guest's /api/me: the funnel's "started", then the trial if it may have one, or the end of its trial
    (once). {"start": text} / {"end": text} / {}."""
    if not accounts.is_guest_id(guest_id):
        return {}
    gid = int(guest_id)
    try:
        funnel.record(gid, "started")
        trial = subscriptions.get_status(gid).get("trial") or {}
        if not trial:
            until = start_web_trial(gid, ip)
            return {"start": trial_start_text(until, web=True)} if until else {}
        if trial.get("started_at") and not trial.get("end_shown") and subscriptions.tier_of(gid) is None:
            with subscriptions._usage_lock:
                sub = subscriptions.get_status(gid)
                sub["trial"] = {**sub["trial"], "end_shown": time.time()}
                subscriptions._save(gid, sub)
            return {"end": end_text(TRIAL)}
    except Exception:
        logger.exception("promo: website visit of %s failed", gid)
    return {}


def web_guest_left(guest_id, paid: bool) -> None:
    """A website guest logged in to an account: a running trial on the guest id ends (the account replaces it) and,
    for a paid account in use, the funnel's "bought"."""
    if not accounts.is_guest_id(guest_id):
        return
    gid = int(guest_id)
    if paid:
        funnel.record(gid, "bought")
    if subscriptions.end_trial(gid):
        logger.info("promo: website trial of %s replaced by a login", gid)


# ---------------------------------------------------------------------------
# The iMD 1-year bonus
# ---------------------------------------------------------------------------

def _account_active(acct: dict) -> bool:
    exp = acct.get("expires_at")
    return (acct.get("access") or "full") == "full" and (not exp or exp > time.time())


def _apply_to_account(username: str, key: str, days: int) -> tuple[str, float | None, str]:
    try:
        r = accounts.shop_renew(username, "basic", days, note=f"iMD bonus {key}"[:200])
    except accounts.AccountError as e:
        return "skipped", None, f"account {username}: {e}"
    return "applied", r.get("expires_at"), f"account {username}"


def _apply(gift: dict, key: str) -> tuple[str, float | None, str]:
    """(state applied/skipped, new end, detail)."""
    days = int(gift.get("days") or IMD_GIFT_DAYS)
    tg = gift.get("tg")
    if tg:
        tg = int(tg)
        acct = accounts.linked_account(tg)
        if acct and (acct.get("access") or "full") == "full":
            state, until, detail = _apply_to_account(acct["username"], key, days)
        else:
            result, until = subscriptions.grant_promo(tg, days, GIFT, IMD_GIFT_CREDITS)
            if result != "applied":
                return "skipped", until, "on a higher plan (Pro or Max): no Basic days added"
            state, detail = "applied", "own Basic days"
            data = _load()
            data["watch"][str(tg)] = {"kind": GIFT, "ends_at": until, "reminded": True}
            _save(data)
        if state == "applied":
            _mark_trial(tg, {"by": GIFT, "at": time.time()})
            funnel.record(tg, "imd_gift")
        return state, until, detail
    name = accounts.username_by_email(gift.get("email"))
    if not name:
        return "pending", None, "no account with that email yet"
    state, until, detail = _apply_to_account(name, key, days)
    if state == "applied":
        did = accounts.account_data_id(name)
        if did:
            funnel.record(did, "imd_gift")
    return state, until, detail


def _finish(data: dict, key: str, state: str, until, detail: str) -> None:
    g = data["gifts"][key]
    g.update(state=state, detail=detail, done_at=time.time() if state != "pending" else None, until=until)
    log = logger.info if state == "applied" else logger.warning
    log("promo: iMD bonus %s (%s) %s: %s", key, g.get("tg") or _mask(g.get("email")), state, detail)


def _mask(email) -> str:
    """An email for the logs without the address itself (customer data stays out of the logs)."""
    if not email:
        return "-"
    name, _, domain = str(email).partition("@")
    return (name[:1] + "***@" + domain) if domain else "***"


def grant_imd_gift(key: str, telegram_id=None, email=None, days: int = IMD_GIFT_DAYS) -> dict:
    """The sales bot delivered an iMD 1 Year unit (`key` names it). {status: applied/pending/skipped, detail, again}."""
    key = str(key or "").strip()[:120]
    if not key:
        raise ValueError("A key is needed.")
    tg = None
    if telegram_id not in (None, ""):
        try:
            tg = int(telegram_id)
        except (TypeError, ValueError):
            raise ValueError("Odd telegram_id.")
        if not _plain_tg(tg):
            tg = None
    mail = None
    if tg is None and email:
        try:
            mail = accounts.clean_email(email)
        except accounts.AccountError:
            mail = None
    if tg is None and not mail and telegram_id in (None, "") and not email:
        raise ValueError("A Telegram id or an email is needed.")
    with _lock:
        data = _load()
        old = data["gifts"].get(key)
        if old:
            return {"status": old.get("state"), "detail": old.get("detail"), "until": old.get("until"), "again": True}
        if tg is None and not mail:
            # an admin's or a website id, or an email the Toolkit can't use: nobody to give it to. Kept as skipped
            # (answered 200) so the sales bot doesn't retry it forever.
            data["gifts"][key] = {"tg": None, "email": None, "days": int(days), "state": "pending", "at": time.time()}
            _finish(data, key, "skipped", None, "no Telegram customer or usable email")
            _save(data)
            return {"status": "skipped", "detail": "no Telegram customer or usable email", "until": None, "again": False}
        data["gifts"][key] = {"tg": tg, "email": mail, "days": int(days), "state": "pending", "at": time.time()}
        known = tg is not None and (str(tg) in subscriptions._load_index() or accounts.linked_account(tg))
        if tg is not None and not known:
            data["pending_tg"].setdefault(str(tg), []).append(key)
            _finish(data, key, "pending", None, "applied at their first visit")
            _save(data)
            return {"status": "pending", "detail": "applied at their first visit", "again": False}
        _save(data)
        state, until, detail = _apply(data["gifts"][key], key)
        data = _load()
        if state == "pending":
            data["pending_email"].setdefault(mail, []).append(key)
        _finish(data, key, state, until, detail)
        _save(data)
    return {"status": state, "detail": detail, "until": until, "again": False}


def _apply_pending_tg(tg_id: int) -> list[float]:
    with _lock:
        data = _load()
        keys = data["pending_tg"].pop(str(tg_id), [])
        if not keys:
            return []
        _save(data)
        out = []
        for key in keys:
            gift = data["gifts"].get(key)
            if not gift or gift.get("done_at"):
                continue
            state, until, detail = _apply(gift, key)
            data = _load()
            _finish(data, key, state, until, detail)
            _save(data)
            if state == "applied" and until:
                out.append(until)
        return out[-1:]


def apply_pending_email(email) -> None:
    """A new account was bought with this email: its waiting iMD bonuses go on it now."""
    try:
        mail = accounts.clean_email(email)
    except accounts.AccountError:
        return
    if not mail:
        return
    with _lock:
        data = _load()
        keys = data["pending_email"].pop(mail, [])
        if not keys:
            return
        _save(data)
        for key in keys:
            gift = data["gifts"].get(key)
            if not gift or gift.get("done_at"):
                continue
            state, until, detail = _apply(gift, key)
            data = _load()
            if state == "pending":
                data["pending_email"].setdefault(mail, []).append(key)
            _finish(data, key, state, until, detail)
            _save(data)


def bought(tg_id) -> None:
    """The sales bot sold this Telegram customer a plan (an account): the funnel's "bought", and a running trial ends
    (the plan replaces it)."""
    if not _plain_tg(tg_id):
        return
    funnel.record(int(tg_id), "bought")
    _mark_trial(int(tg_id), {"by": "bought", "at": time.time()})
    if subscriptions.end_trial(int(tg_id)):
        with _lock:
            data = _load()
            data["watch"].pop(str(int(tg_id)), None)
            _save(data)
        logger.info("promo: trial of %s replaced by a bought plan", tg_id)


# ---------------------------------------------------------------------------
# Reminder and end messages
# ---------------------------------------------------------------------------

def due_messages(now: float | None = None) -> list[tuple[int, str, str]]:
    """(tg id, what: "reminder"/"end", kind) due now; marks them so each is sent once. Someone whose free days were
    replaced by a plan (an account, a paid grant) is dropped without a message."""
    now = time.time() if now is None else now
    out = []
    with _lock:
        data = _load()
        changed = False
        for key, w in list(data["watch"].items()):
            tg = int(key)
            sub = subscriptions.get_status(tg)
            src, until = sub.get("premium_source"), sub.get("premium_until") or 0
            linked = accounts.linked_account(tg)
            if (linked and _account_active(linked)) or src not in subscriptions.PROMO_SOURCES:
                data["watch"].pop(key)
                changed = True
                continue
            if sub.get("plan") == "premium" and until > now:
                if until != w.get("ends_at"):
                    w["ends_at"], changed = until, True
                if not w.get("reminded") and w.get("kind") == TRIAL and until - now <= REMIND_BEFORE:
                    w["reminded"], changed = True, True
                    if until - now > 3600:
                        out.append((tg, "reminder", TRIAL))
                continue
            data["watch"].pop(key)
            changed = True
            out.append((tg, "end", src or w.get("kind") or TRIAL))
        if changed:
            _save(data)
    return out


async def send_due(bot, now: float | None = None) -> int:
    """Sends what due_messages() returns: the reminder, or the end message with the plans and the buy button (the
    same plans text and button the bot's My Plan / limit flow shows). Returns how many were sent."""
    import asyncio
    from customer_flow import _plans_text
    from keyboards import sales_bot_kb
    from config import SALES_BOT_NAME
    sent = 0
    for tg, what, kind in await asyncio.to_thread(due_messages, now):
        try:
            if what == "reminder":
                ends = subscriptions.get_status(tg).get("premium_until") or time.time()
                await bot.send_message(chat_id=tg, text=trial_reminder_text(ends),
                                       reply_markup=sales_bot_kb(SALES_BOT_USERNAME, SALES_BOT_NAME))
            else:
                from telegram_helpers import md
                await bot.send_message(chat_id=tg, text=md(end_text(kind)) + "\n\n" + _plans_text(),
                                       parse_mode="Markdown",
                                       reply_markup=sales_bot_kb(SALES_BOT_USERNAME, SALES_BOT_NAME))
                funnel.record(tg, "plans")
            sent += 1
        except Exception as exc:
            logger.warning("promo: %s for %s not sent (%s)", what, tg, exc.__class__.__name__)
        await asyncio.sleep(0.05)
    return sent


async def watch_loop(bot) -> None:
    import asyncio
    await asyncio.sleep(60)
    while True:
        try:
            await send_due(bot)
        except Exception:
            logger.exception("promo: watch loop failed")
        await asyncio.sleep(WATCH_EVERY)
