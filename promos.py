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
    (an IPv4 address or an IPv6 /64, kept only as a keyed hash), ever -- a Telegram trial
    started in the Mini App counts for its network too, so one person can't stack both there -- and at most
    WEB_TRIALS_PER_DAY a day in all. No chat: the start text and, once, the end with the plans come back in /api/me;
    logging in to an account ends it (web_login: web_guest_left). Storage: its uploads are capped at
    WEB_TRIAL_MAX_UPLOAD_MB a book (webapp_api._upload_limit) and deleted when the trial ends (purge_guest_books: at
    the end's /api/me, on leaving without buying, and hourly in watch_loop for guests that never came back); a guest
    that logged in to a paid account keeps them.
  * TRIAL_DAYS of Basic with TRIAL_CREDITS credits; the start message, a reminder about a day before the end and the
    end message with the plans (watch_loop, from bot.py). A plan bought during it replaces it
    (subscriptions.end_trial / grant_premium); it never runs over a paid plan (only a non-payer gets one).

The iMD bonus (grant_imd_gift, from the sales bot's POST /api/shop/imd_gift once it delivers an iMD 1 Year unit):
  * one per delivered unit (its key): the same key again changes nothing.
  * a Telegram customer: applied now when the Toolkit knows them, else kept and applied at their first visit
    (on_visit). Basic days (the trial, a bonus, a paid Basic) get IMD_GIFT_DAYS more; a Pro or Max plan gets nothing
    (skipped and logged: never lower days under a higher plan). On an account linked to them (or, for a website-only
    customer, the account with their email): the same rule, through accounts.shop_renew (Basic days added; refused
    while a higher plan runs). A website customer with no account yet gets one (owner, 18 Dec 2026): a Basic account
    with the bonus's days, its email theirs, a username made from it (accounts.free_username_for_email) and the
    password the sales bot sent (it gives the customer the login; the same key again answers with the same username).
    Without a password (an older sales bot) an email with no account waits until an account with that email is bought.
  * it counts as their trial (no separate trial afterwards).

Storage: STORAGE_DIR/_admin/promos.json: gifts {key: {...}}, pending_tg {tg: [key]}, pending_email {email: [key]},
watch {tg: {kind, ends_at, reminded}} (who gets the reminder / end message), nets {network hash: {at, by}} (the
networks that ever had a trial; kept for good), web_day {day, n} (today's website trials).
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
import sample_book
import subscriptions
from config import (IMD_GIFT_CREDITS, IMD_GIFT_DAYS, SALES_BOT_USERNAME, STORAGE_DIR, TRIAL_CREDITS, TRIAL_DAYS,
                    WEB_TRIALS_PER_DAY, WEB_TRIALS_PER_NETWORK)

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
    if web:   # shown over big buttons (app.js trialWelcome): no list of things to try
        return (f"🎁 You have {TRIAL_DAYS} days of Medical Toolkit Basic free, until {_date(ends_at)} (UTC), with "
                f"{TRIAL_CREDITS} AI credits (about {TRIAL_CREDITS // 2} questions). No payment, no sign-up. "
                + ("A sample book is ready to ask. The other specialty books come with a plan." if sample_book.ready()
                   else "The specialty books come with a plan."))
    sample = sample_book.ready()
    return (f"🎁 You have {TRIAL_DAYS} days of Medical Toolkit Basic free: every Basic tool on your own books, with "
            f"{TRIAL_CREDITS} AI credits (about {TRIAL_CREDITS // 2} questions). The {'other ' if sample else ''}specialty books come with a plan. "
            "Things to try:\n"
            + ("• 🔎 Ask the sample book a question: it is ready in the app, under Ask\n" if sample else "") +
            "• 📚 Upload your own book (up to 5) and ask it questions\n"
            "• 📝 Make a chapter summary, a quiz or flashcards\n"
            "• 🩺 Practise a patient case\n"
            "• 💊 Ask about a drug or check interactions\n\n"
            f"Your free Basic runs until {_date(ends_at)} (UTC). Tap 💬 Ask AI (the menu button) to open the app.")


# The bot's /start for someone not paying (owner, 20 Dec 2026: "/start sells"): what they get and three things to try,
# all real features (the reader's highlighter, Ask across the library, the interaction checker).
START_TRY = ("Three things to try first:\n"
             "📖 Upload a medical book, read and highlight it\n"
             "🔎 Ask your book a question\n"
             "💊 Check two drugs for interactions\n\n"
             "Tap “Open app” below to start.")
# The same for a guest whose trial is over: no uploads and no specialty books without a plan
START_TRY_GUEST = ("Free to use:\n"
                   "💊 Check two drugs for interactions\n"
                   "📖 Look up a drug's doses and ask about it\n"
                   "🧮 Use the clinical calculators\n\n"
                   "Tap “Open app” below to start.")
BOT_SHORT_DESCRIPTION = (f"Medical books, AI answers and drug checks in one app. {TRIAL_DAYS} days of Basic free, "
                         "no sign-up. t.me/medical_toolkit")
BOT_DESCRIPTION = ("Medical Toolkit: your study and clinical companion.\n\n"
                   "📖 Read and highlight medical books\n"
                   "🔎 Ask your books questions and get answers with the page\n"
                   "💊 Check drug interactions and doses\n"
                   "📝 Summaries, quizzes and flashcards\n\n"
                   f"🎁 Try it free: {TRIAL_DAYS} days of Basic, no payment and no sign-up. Tap Start.\n"
                   "🎬 How it works: t.me/medical_toolkit")


def start_text(tg_id) -> str | None:
    """/start's text for someone not paying: a new person (their free days to come), someone on free Basic days, or a
    guest whose trial is over. None for paying users and the admin (they keep the usual welcome)."""
    if not _plain_tg(tg_id):
        return None
    tg_id = int(tg_id)
    try:
        if _paying_now(tg_id):
            return None
        info = promo_info(tg_id)
        tries = START_TRY
        if info:
            left = "1 day" if info["days_left"] == 1 else f"{info['days_left']} days"
            head = f"🎁 Your free Medical Toolkit Basic is on: {left} left."
        elif trial_eligible(tg_id):
            head = f"🎁 You get {TRIAL_DAYS} days of Medical Toolkit Basic free: no payment, no sign-up."
        else:
            tries = START_TRY_GUEST
            head = (f"Guest mode is free: unlimited interaction checks, the drug look-up, the calculators and a few AI "
                    f"questions a day. A plan from "
                    f"@{SALES_BOT_USERNAME} opens your books, the specialty books and everything else.")
    except Exception:
        logger.exception("promo: start text for %s failed", tg_id)
        return None
    return f"Welcome to Medical Toolkit 👋\n\n{head}\n\n{tries}"


def trial_reminder_text(ends_at: float) -> str:
    return (f"⏳ Your free Medical Toolkit Basic ends in about a day ({_date(ends_at)}). Make the most of it -- or keep "
            f"it going with a plan from @{SALES_BOT_USERNAME}.")


def end_text(kind: str) -> str:
    what = (f"Your {TRIAL_DAYS} free days of Medical Toolkit Basic have ended" if kind == TRIAL else
            "Your free Medical Toolkit Basic days from your Medic Accounts subscription have ended")
    return f"{what}, so guest limits apply again. To keep everything, choose a plan:"


def gift_applied_text(until: float) -> str:
    return (f"🎁 Your bonus with your Medic Accounts subscription is on: Medical Toolkit Basic free until {_date(until)} (UTC). "
            "Tap 💬 Ask AI (the menu button) to open the app.")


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
            _count_net(data, _net_key(ip), "tg", now)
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
    elif (accounts.linked_account(int(user_id)) or {}).get("access") == "free":
        pass                                   # a free account with the rest of its trial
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

def network(ip) -> str:
    """The client's network, for limits: an IPv4 address, or an IPv6 address's /64 (one home or phone line gets a
    whole /64, so a new address in it is still the same network)."""
    text = str(ip or "?").strip()
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return text
    if addr.version == 6 and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    if addr.version == 6:
        return str(ipaddress.ip_network(f"{addr.exploded.split('%')[0]}/64", strict=False).network_address) + "/64"
    return str(addr)


def _net_key(ip) -> str:
    """A keyed hash of the client's network."""
    import web_guest
    return "net:" + web_guest._ip_key(network(ip))


def _net_trials(data: dict, net: str) -> int:
    """How many trials this network has had (an entry from before 25 Dec 2026 has no count: one)."""
    entry = data["nets"].get(net)
    return int(entry.get("n") or 1) if entry else 0


def _count_net(data: dict, net: str, by: str, now: float) -> None:
    data["nets"][net] = {"at": now, "by": by, "n": _net_trials(data, net) + 1}


def start_web_trial(guest_id, ip) -> float | None:
    """A website guest's trial, if this guest id never had one, its network had fewer than
    WEB_TRIALS_PER_NETWORK, ever, and today's WEB_TRIALS_PER_DAY aren't used up. Returns its end, or None."""
    if not accounts.is_guest_id(guest_id) or not ip:
        return None
    gid = int(guest_id)
    with _lock:
        sub = subscriptions.get_status(gid)
        trial = sub.get("trial")
        # refused only for its network: asked again, now that a network may have several (or from another network)
        if (trial and trial.get("refused") != "network") or _ever_paid(sub) or subscriptions.tier_of(gid) is not None:
            return None
        now = time.time()
        data = _load()
        net = _net_key(ip)
        if _net_trials(data, net) >= WEB_TRIALS_PER_NETWORK:
            if not trial:
                _mark_trial(gid, {"refused": "network", "at": now})
                logger.info("promo: no website trial for %s (its network had %s)", gid, WEB_TRIALS_PER_NETWORK)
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
        info = {"started_at": now, "ends_at": until, "web": True}
        if trial:
            _set_trial(gid, refused=None, **info)                      # it was refused for its network before
        else:
            _mark_trial(gid, info)
        _count_net(data, net, "web", now)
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
        if not trial or trial.get("refused") == "network":
            until = start_web_trial(gid, ip)
            return {"start": trial_start_text(until, web=True)} if until else {}
        if trial.get("started_at") and not trial.get("end_shown") and subscriptions.tier_of(gid) is None:
            _set_trial(gid, end_shown=time.time())
            removed = purge_guest_books(gid)
            return {"end": end_text(TRIAL) + (f"\n\n{BOOKS_REMOVED}" if removed else "")}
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
        if subscriptions.get_status(gid).get("trial"):
            _set_trial(gid, keep="bought")                  # a buyer's uploads are never deleted
    if subscriptions.end_trial(gid):
        logger.info("promo: website trial of %s replaced by a login", gid)
    if not paid:
        _set_trial(gid, left_at=time.time())
        purge_guest_books(gid)


BOOKS_REMOVED = "Books you uploaded during the trial have been removed."
PURGE_AFTER = 86400            # the cleanup: guests whose trial ended more than this long ago
PURGE_EVERY = 3600
FOLDER_GONE_AFTER = 40 * 86400  # past a guest cookie's 30 days: nobody can use that guest id any more
_last_purge = {"at": 0.0}


def _set_trial(gid: int, **fields) -> None:
    with subscriptions._usage_lock:
        sub = subscriptions.get_status(gid)
        if sub.get("trial"):
            sub["trial"] = {**sub["trial"], **fields}
            subscriptions._save(gid, sub)


def purge_guest_books(guest_id) -> int:
    """A website guest's trial is over (or it left without buying): its own uploaded books go -- the files (also their
    bucket copies), search indexes, covers, shelf entries and per-book notes -- and its library folder. Specialty
    library books (references) and anything outside this guest's own folder are never touched. Never while it is on
    the trial, never for a guest that bought (keep). Idempotent; each step's failure is only logged. Returns how many
    books went."""
    if not accounts.is_guest_id(guest_id):
        return 0
    gid = int(guest_id)
    import shutil
    import book_store
    import library
    from paths import user_dir
    try:
        trial = subscriptions.get_status(gid).get("trial") or {}
        if trial.get("keep") or subscriptions.tier_of(gid) is not None:
            return 0
        own_root = os.path.realpath(os.path.join(STORAGE_DIR, str(gid))) + os.sep
        removed = 0
        for bid, entry in list(library.list_books(gid).items()):
            if library.is_shared_ref(entry):
                continue
            try:
                library.remove_book(gid, bid, delete_file=False)
                path = entry.get("pdf_path") or ""
                if path and os.path.realpath(path).startswith(own_root):
                    try:
                        os.remove(path)
                    except OSError:
                        pass
                    book_store.delete(path)
                import covers
                import pdf_qa
                pdf_qa.delete_index(bid)
                covers.delete_covers(bid)
                for fn in (library.delete_qa_sessions_for_book, library.delete_quiz_attempts_for_book):
                    fn(gid, bid)
                import case_practice
                import flashcards
                import notes
                import reader_tools
                for fn in (case_practice.delete_for_book, notes.delete_notes_for_book,
                           reader_tools.delete_highlights_for_book, flashcards.delete_deck):
                    fn(gid, bid)
                removed += 1
            except Exception:
                logger.exception("promo: couldn't remove book %s of guest %s", bid, gid)
        lib_dir = os.path.join(user_dir(gid), "library")
        if os.path.realpath(lib_dir).startswith(own_root):
            shutil.rmtree(lib_dir, ignore_errors=True)
        if trial:
            _set_trial(gid, purged_at=time.time())
        if removed:
            logger.info("promo: %s uploaded book(s) of website guest %s removed after its trial", removed, gid)
        return removed
    except Exception:
        logger.exception("promo: cleanup of guest %s failed", gid)
        return 0


def purge_ended_guests(now: float | None = None) -> int:
    """The cleanup (watch_loop, hourly): website guests whose trial ended more than PURGE_AFTER ago and still have
    uploads on disk lose them; a guest folder nobody can use any more (trial started over FOLDER_GONE_AFTER ago) goes
    whole. Returns how many guests were cleaned."""
    import shutil
    now = time.time() if now is None else now
    done = 0
    try:
        names = os.listdir(STORAGE_DIR)
    except OSError:
        return 0
    for name in names:
        if not name.isdigit() or not accounts.is_guest_id(int(name)):
            continue
        gid = int(name)
        try:
            trial = subscriptions.get_status(gid).get("trial") or {}
            started, ends = trial.get("started_at"), trial.get("ends_at") or 0
            if not started or trial.get("keep") or subscriptions.tier_of(gid) is not None:
                continue
            ended = min(x for x in (ends, trial.get("left_at"), trial.get("end_shown")) if x)
            if ended > now - PURGE_AFTER:
                continue
            if started < now - FOLDER_GONE_AFTER:
                shutil.rmtree(os.path.join(STORAGE_DIR, name), ignore_errors=True)
                done += 1
            elif os.path.exists(os.path.join(STORAGE_DIR, name, "library")) or library_has_own(gid):
                purge_guest_books(gid)
                done += 1
        except Exception:
            logger.exception("promo: cleanup of guest %s failed", name)
    return done


def library_has_own(gid: int) -> bool:
    import library
    return bool(library.own_books(gid))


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
        if acct and (acct.get("access") or "full") in ("full", "free"):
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
    name = _account_for(gift.get("email"))
    if not name:
        return "pending", None, "no account with that email yet"
    state, until, detail = _apply_to_account(name, key, days)
    if state == "applied":
        did = accounts.account_data_id(name)
        if did:
            funnel.record(did, "imd_gift")
    return state, until, detail


def _account_for(email) -> str | None:
    """The account a website customer's bonus for this email goes on. Not a free account whose email was only typed at
    sign-up: anyone could type a customer's address to collect their bonus. That customer gets an account of their own."""
    name = accounts.username_by_email(email)
    a = (accounts.account(name) or {}) if name else {}
    return None if a.get("access") == "free" and a.get("email_typed") else name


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


def grant_imd_gift(key: str, telegram_id=None, email=None, days: int = IMD_GIFT_DAYS, password=None) -> dict:
    """The sales bot delivered a unit with the bonus (`key` names it). {status: applied/pending/skipped, detail, again,
    username (the account it went on, for an email), new_account (made now for this website customer)}."""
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
        password = str(password or "")
        if (old and old.get("state") == "pending" and old.get("email") and not old.get("tg") and password
                and mail and old.get("email") == mail):
            # waiting for an account with this email (before accounts were made for them): made now
            waiting = data["pending_email"].get(mail) or []
            if key in waiting:
                waiting.remove(key)
                if not waiting:
                    data["pending_email"].pop(mail, None)
            old = None
        elif old:
            return {"status": old.get("state"), "detail": old.get("detail"), "until": old.get("until"), "again": True,
                    "username": old.get("username"), "new_account": bool(old.get("new_account"))}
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
        username, new_account = None, False
        if mail and tg is None:
            username = _account_for(mail)
            if username and password and (accounts.account(username) or {}).get("note") == f"bonus {key}"[:200]:
                username = None   # made by this very key before a crash: shop_create answers it again (same password)
        if mail and tg is None and not username and password:
            state, until, detail, username = _new_account_for(mail, password, key, int(days))
            new_account = state == "applied"
        else:
            state, until, detail = _apply(data["gifts"][key], key)
        data = _load()
        if state == "pending":
            data["pending_email"].setdefault(mail, []).append(key)
        if username and state == "applied":
            data["gifts"][key].update(username=username, new_account=new_account)
        _finish(data, key, state, until, detail)
        _save(data)
    return {"status": state, "detail": detail, "until": until, "again": False,
            "username": username if state == "applied" else None, "new_account": new_account}


def _new_account_for(mail: str, password: str, key: str, days: int):
    """A website customer's bonus with no Toolkit account yet: a Basic account for `days` with their email.
    (state, until, detail, username)."""
    try:
        made = _account_for(mail)   # made by this key before a crash (its note says so)
        name = made or accounts.free_username_for_email(mail)
        r = accounts.shop_create(name, password, mail, "basic", days, note=f"bonus {key}"[:200])
    except accounts.AccountError as e:
        return "skipped", None, f"no account made: {e}", None
    try:
        did = accounts.account_data_id(r["username"])
        if did:
            funnel.record(did, "imd_gift")
    except Exception:
        logger.exception("promo: the funnel couldn't record bonus %s", key)
    return "applied", r.get("expires_at"), f"new account {r['username']}", r["username"]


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
    from keyboards import my_plan_kb
    from config import SALES_BOT_NAME
    sent = 0
    for tg, what, kind in await asyncio.to_thread(due_messages, now):
        try:
            if what == "reminder":
                ends = subscriptions.get_status(tg).get("premium_until") or time.time()
                await bot.send_message(chat_id=tg, text=trial_reminder_text(ends),
                                       reply_markup=my_plan_kb(SALES_BOT_USERNAME, SALES_BOT_NAME))
            else:
                from telegram_helpers import md
                await bot.send_message(chat_id=tg, text=md(end_text(kind)) + "\n\n" + _plans_text(),
                                       parse_mode="Markdown",
                                       reply_markup=my_plan_kb(SALES_BOT_USERNAME, SALES_BOT_NAME))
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
        if time.time() - _last_purge["at"] >= PURGE_EVERY:
            _last_purge["at"] = time.time()
            try:
                await asyncio.to_thread(purge_ended_guests)     # 🎁 website trials' uploads, after they ended
            except Exception:
                logger.exception("promo: guest cleanup failed")
        await asyncio.sleep(WATCH_EVERY)
