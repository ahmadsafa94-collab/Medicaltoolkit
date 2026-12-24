"""
One account, one set of data: the one-time move of existing data.

Until now an account's data was stored under whichever id was acting: the
linked Telegram id in the chat and the Mini App, a website id on the
website. Everything is now stored under the account's data id
(accounts.data_uid), so what an account already has under a Telegram id is
merged into its data id here, once per account, at startup (run_startup,
called from bot.main before anything is served).

Which Telegram folders belong to an account:
  * at startup, only the Telegram account logged in to it right now;
  * any other Telegram account (one that logged in to it earlier, or a
    guest logging in now) only when the person says so: after a login the
    bot asks "bring them in / keep them apart" (offer_for, accept_offer,
    decline). A "keep them apart" is kept; nothing moves without a yes.
Never an admin's Telegram id, and never a Telegram id that was moved before
(each is moved at most once, to one account; _admin/data_moves.json).

How it is kept safe:
  * Book PDFs are NOT moved: a book's entry carries its file's full path,
    so the entry moves to the account's shelf and the file (and its copy in
    the bucket, keyed by that path) stays where it is. No file is copied,
    renamed or deleted, on the volume or in the bucket.
  * Every other state file (JSON) is MERGED into the data id's file -- union
    by id, the account's existing entry wins a clash, nothing is dropped --
    written to a temp file and renamed over the destination. Only after
    that is the source file moved (a rename, not a delete) into
    <old id>/_moved_to_account/, where it stays as a spare copy.
  * Merging the same source twice gives the same result, so a crash at any
    point is repaired by the next start doing it again.
  * subscription.json stays with the Telegram id (its own Premium, block
    flag); the language and today's counters are copied to the data id.
"""

import json
import logging
import os
import secrets
import threading
import time

import accounts
import cost_ledger
import subscriptions
from config import ADMIN_USER_IDS, STORAGE_DIR

logger = logging.getLogger(__name__)

_MOVES_PATH = os.path.join(STORAGE_DIR, "_admin", "data_moves.json")
ARCHIVE_DIR = "_moved_to_account"
_lock = threading.RLock()

# Inside a user's folder: never merged. The library folder holds the PDFs
# (they stay put, see above); the rest are working folders and spare copies.
_SKIP_TOP = {"library", "shelf_chapter_sends", "chapters", ARCHIVE_DIR}
_SKIP_FILES = {"subscription.json", "library.json"}   # handled on their own
_ID_KEYS = ("id", "session_id", "attempt_id", "request_id")


# ---------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------

def _read_json(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write_json(path: str, data) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{secrets.token_hex(4)}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _load_moves() -> dict:
    data = _read_json(_MOVES_PATH)
    data = data if isinstance(data, dict) else {}
    data.setdefault("moved", {})
    return data


def moved_to(telegram_id: int) -> dict | None:
    """{username, data_id, ts, done} when this Telegram id's data was moved to an account, else None."""
    return _load_moves()["moved"].get(str(int(telegram_id)))


def _user_path(user_id: int) -> str:
    return os.path.join(STORAGE_DIR, str(int(user_id)))


# ---------------------------------------------------------------------
# Merging
# ---------------------------------------------------------------------

def _list_key(items: list) -> str | None:
    if not items or not all(isinstance(i, dict) for i in items):
        return None
    for key in _ID_KEYS:
        if all(key in i for i in items):
            return key
    return None


def merge_values(dst, src):
    """
    `src` merged into `dst`; nothing in either is lost and what `dst`
    already has wins a clash. Dicts: union of keys (shared keys merged the
    same way). Lists of records with an id: union by id. Other lists: the
    items of `src` that `dst` doesn't have are appended. Doing it twice
    changes nothing more.
    """
    if isinstance(dst, dict) and isinstance(src, dict):
        out = dict(dst)
        for k, v in src.items():
            out[k] = merge_values(dst[k], v) if k in dst else v
        return out
    if isinstance(dst, list) and isinstance(src, list):
        key = _list_key(dst + src)
        out = list(dst)
        if key:
            have = {i[key] for i in dst}
            out.extend(i for i in src if i[key] not in have)
        else:
            out.extend(i for i in src if i not in dst)
        return out
    return dst


def _archive(src_root: str, rel: str) -> None:
    """Set a merged source file aside inside its own folder (a rename; nothing is deleted)."""
    src = os.path.join(src_root, rel)
    dest = os.path.join(src_root, ARCHIVE_DIR, rel)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    if os.path.exists(dest):
        base, ext = os.path.splitext(dest)
        dest = f"{base}.{int(time.time())}-{secrets.token_hex(2)}{ext}"
    os.replace(src, dest)


def _set_aside(path: str) -> None:
    """An unreadable file is renamed next to itself (".unreadable-<time>"), never deleted."""
    dest = f"{path}.unreadable-{int(time.time())}-{secrets.token_hex(2)}"
    os.replace(path, dest)
    logger.warning("Shared data: %s isn't readable JSON; set aside as %s", path, dest)


def _merge_file(src_root: str, dst_root: str, rel: str) -> bool:
    src = os.path.join(src_root, rel)
    dst = os.path.join(dst_root, rel)
    src_data = _read_json(src)
    if src_data is None:
        # Unreadable: nothing to merge; it stays where it is, untouched.
        logger.warning("Shared data: %s isn't readable JSON; left in place", src)
        return False
    if os.path.exists(dst):
        dst_data = _read_json(dst)
        if dst_data is None:
            _set_aside(dst)
            _write_json(dst, src_data)
        else:
            merged = merge_values(dst_data, src_data)
            if merged != dst_data:
                _write_json(dst, merged)
    else:
        _write_json(dst, src_data)
    _archive(src_root, rel)
    return True


def _merge_shelf(src_id: int, dst_id: int) -> int:
    """
    The shelf: the books' entries join the account's shelf. Each keeps its
    pdf_path, so the file stays where it is (and where its bucket copy is).
    A specialty book both sides have keeps the account's entry, plus the
    other side's "in my books" mark, chapters and bookmark where it has none.
    """
    src_root = _user_path(src_id)
    src_path = os.path.join(src_root, "library.json")
    src_reg = _read_json(src_path)
    if not isinstance(src_reg, dict):
        return 0
    dst_path = os.path.join(_user_path(dst_id), "library.json")
    dst_reg = _read_json(dst_path) if os.path.exists(dst_path) else {}
    if not isinstance(dst_reg, dict):
        _set_aside(dst_path)
        dst_reg = {}
    out = dict(dst_reg)
    added = 0
    for book_id, entry in src_reg.items():
        mine = out.get(book_id)
        if mine is None:
            out[book_id] = entry
            added += 1
            continue
        if not isinstance(mine, dict) or not isinstance(entry, dict):
            continue
        mine = dict(mine)
        if entry.get("in_library") and not mine.get("in_library"):
            mine["in_library"] = True
            mine["added_to_library_at"] = entry.get("added_to_library_at")
        if entry.get("chapters") and not mine.get("chapters"):
            mine["chapters"] = entry["chapters"]
            mine["chapters_status"] = entry.get("chapters_status", "done")
            mine["chapters_error"] = None
        for field in ("bookmark_page", "cover_color"):
            if mine.get(field) is None and entry.get(field) is not None:
                mine[field] = entry[field]
        out[book_id] = mine
    if out != dst_reg or not os.path.exists(dst_path):
        _write_json(dst_path, out)
    _archive(src_root, "library.json")
    return added


def _merge_settings(src_id: int, dst_id: int) -> None:
    """
    subscription.json stays with the Telegram id (its own Premium days and
    block flag are about that person). The data id gets the language and
    specialty when it has none of its own, the higher of each of today's
    counters, and the block flag if set.
    """
    if not os.path.exists(subscriptions._sub_path(src_id)):
        return
    with subscriptions._usage_lock:
        src = subscriptions._load(src_id)
        had = os.path.exists(subscriptions._sub_path(dst_id))
        dst = subscriptions._load(dst_id)
        before = json.dumps(dst, sort_keys=True)
        if not had:
            dst["language"] = src.get("language") or dst["language"]
        if not dst.get("specialty") and src.get("specialty"):
            dst["specialty"] = src["specialty"]
        for group in ("usage", "month_usage", "week_usage"):
            for k, v in (src.get(group) or {}).items():
                if isinstance(v, (int, float)):
                    dst[group][k] = max(dst[group].get(k, 0), v)
        for k, v in (src.get("trial_used") or {}).items():
            dst["trial_used"][k] = bool(dst["trial_used"].get(k)) or bool(v)
        if src.get("blocked"):
            dst["blocked"] = True
        if not had or json.dumps(dst, sort_keys=True) != before:
            subscriptions._save(dst_id, dst)


def merge_user_data(src_id: int, dst_id: int) -> dict:
    """Merge everything stored under `src_id` into `dst_id` (see the module docstring). Returns counts."""
    src_id, dst_id = int(src_id), int(dst_id)
    if src_id == dst_id:
        return {"files": 0, "books": 0}
    src_root, dst_root = _user_path(src_id), _user_path(dst_id)
    stats = {"files": 0, "books": 0}
    if not os.path.isdir(src_root):
        return stats
    os.makedirs(dst_root, exist_ok=True)
    stats["books"] = _merge_shelf(src_id, dst_id)
    _merge_settings(src_id, dst_id)
    for dirpath, dirnames, filenames in os.walk(src_root):
        rel_dir = os.path.relpath(dirpath, src_root)
        if rel_dir == ".":
            dirnames[:] = [d for d in dirnames if d not in _SKIP_TOP
                           and not d.startswith(("upload-", "split-", "."))]
        for fn in sorted(filenames):
            if not fn.endswith(".json") or fn.startswith(".") or ".tmp" in fn:
                continue
            rel = fn if rel_dir == "." else os.path.join(rel_dir, fn)
            if rel in _SKIP_FILES:
                continue
            if _merge_file(src_root, dst_root, rel):
                stats["files"] += 1
    return stats


# ---------------------------------------------------------------------
# Stores outside the user folders
# ---------------------------------------------------------------------

def _merge_drug_history(src_id: int, dst_id: int) -> None:
    """user_history.json: recent drug lookups and bookmarks, one file for everyone."""
    import user_history
    data = user_history._load()
    src = data.get(str(src_id))
    if not isinstance(src, dict):
        return
    dst = data.setdefault(str(dst_id), {"recent": [], "bookmarks": []})
    for field, cap in (("recent", user_history.MAX_RECENT), ("bookmarks", user_history.MAX_BOOKMARKS)):
        have = {str(x).lower() for x in dst.get(field) or []}
        merged = list(dst.get(field) or []) + [x for x in src.get(field) or [] if str(x).lower() not in have]
        dst[field] = merged[:cap]
    data.pop(str(src_id), None)
    data.setdefault("_moved", {})[str(src_id)] = src   # spare copy, as with the files
    user_history._save(data)


def _move_appeals(src_id: int, dst_id: int) -> None:
    """Refused uploads waiting for an appeal belong to the account too."""
    import book_check
    with book_check._lock:
        data = book_check._load()
        changed = False
        for r in data.values():
            if isinstance(r, dict) and r.get("user_id") == src_id:
                r["user_id"] = dst_id
                changed = True
        if changed:
            book_check._save(data)


def _carry_spend(src_id: int, dst_id: int, acct: dict) -> float:
    """
    What the Telegram id spent in the account's current credit month while
    it was linked to it is counted once under the data id (one ledger
    entry), so the month's credits aren't handed out again. Returns the USD.
    """
    if cost_ledger.has_carry(dst_id, src_id):
        return 0.0
    anchor = acct.get("access_start") or acct.get("created") or time.time()
    start = subscriptions.credit_month(anchor)[0]
    start = max(start, float(acct.get("linked_at") or 0))
    usd = cost_ledger.spend_since(src_id, start)
    if usd > 0:
        cost_ledger.record_carried(dst_id, usd, src_id)
    return usd


# ---------------------------------------------------------------------
# Moving one Telegram id's data to an account
# ---------------------------------------------------------------------

def adopt(telegram_id: int, username: str, carry_spend: bool = False, consented: bool = False) -> dict | None:
    """
    Merge a Telegram id's data into the account's data id, once ever per
    Telegram id. Returns the counts, or None when nothing was (to be) done:
    an admin's id, an id moved before, no such account.
    """
    tg = int(telegram_id)
    if tg in ADMIN_USER_IDS or accounts.is_data_id(tg):
        return None
    with _lock:
        acct = accounts.account(username)
        dst = accounts.account_data_id(username)
        if acct is None or dst is None:
            return None
        moves = _load_moves()
        if str(tg) in moves.get("declined", {}) and not consented:
            return None             # the person chose to keep them apart
        moves.get("declined", {}).pop(str(tg), None)
        mark = moves["moved"].get(str(tg))
        if mark and (mark.get("done") or accounts.current_name(mark.get("username")) != accounts.current_name(username)):
            return None
        if not mark:
            # Recorded BEFORE anything moves: an interrupted move is finished
            # by the next start, to the same account and no other.
            moves["moved"][str(tg)] = {"username": username, "data_id": dst, "ts": time.time(), "done": False}
            _write_json(_MOVES_PATH, moves)
        stats = merge_user_data(tg, dst)
        _merge_drug_history(tg, dst)
        _move_appeals(tg, dst)
        stats["carried_usd"] = round(_carry_spend(tg, dst, acct), 4) if carry_spend else 0.0
        moves = _load_moves()
        moves["moved"][str(tg)]["done"] = True
        moves["moved"][str(tg)]["finished"] = time.time()
        moves["moved"][str(tg)].update(stats)
        _write_json(_MOVES_PATH, moves)
    logger.warning("SHARED DATA moved Telegram id %s into account %s (data id %s): %s", tg, username, dst, stats)
    try:
        accounts.log_event(username, {"kind": "data_merged", "telegram_id": tg,
                                      "detail": f"{stats['books']} book(s), {stats['files']} file(s)"})
    except Exception:
        logger.exception("Couldn't log the data move on account %s", username)
    return stats


def _former_logins() -> dict[int, dict[str, float]]:
    """{telegram id: {username: last login ts}} from every account's log (and the older spend_ids lists)."""
    out: dict[int, dict[str, float]] = {}
    data = accounts._load()
    for name, a in data.items():
        for tg in a.get("spend_ids") or []:
            try:
                out.setdefault(int(tg), {}).setdefault(name, 0.0)
            except (TypeError, ValueError):
                pass
        try:
            with open(os.path.join(accounts._LOG_DIR, f"{name}.jsonl"), encoding="utf-8") as f:
                for line in f:
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if e.get("kind") == "login" and e.get("telegram_id"):
                        seen = out.setdefault(int(e["telegram_id"]), {})
                        seen[name] = max(seen.get(name, 0.0), float(e.get("ts") or 0.0))
        except OSError:
            pass
    return out


def run_startup() -> dict:
    """
    Once per account (marker "data_merged" on the account): give it its data
    id and merge in the data of its Telegram account(s). Safe to run at every
    start; an account that failed is tried again at the next one. Blocking.
    """
    report = {"accounts": 0, "moved": 0, "skipped": []}
    with _lock:
        accounts.linked_account(0)   # gives every account its data id
        data = accounts._load()
        pending = [n for n, a in data.items() if not a.get("data_merged")]
        unfinished = [(int(tg), accounts.current_name(m["username"])) for tg, m in _load_moves()["moved"].items()
                      if not m.get("done") and accounts.current_name(m.get("username")) in data]
        if not pending and not unfinished:
            return report
        _safety_backup()
        linked_now = {int(a["telegram_id"]) for a in data.values() if a.get("telegram_id")}
        former = _former_logins()
        for tg, name in unfinished:      # a move a crash interrupted
            try:
                linked = (data.get(name) or {}).get("telegram_id")
                if adopt(tg, name, carry_spend=bool(linked) and int(linked) == tg):
                    report["moved"] += 1
            except Exception:
                logger.exception("Shared data: finishing the move of %s into %s failed", tg, name)
        for name in pending:
            acct = data[name]
            try:
                tg = acct.get("telegram_id")
                if tg:
                    if int(tg) in ADMIN_USER_IDS:
                        report["skipped"].append((int(tg), name, "admin"))
                    elif adopt(int(tg), name, carry_spend=True):
                        report["moved"] += 1
                # Telegram accounts that were logged in to it before and aren't
                # now are not merged here: one may have logged out on purpose,
                # or be someone else. Each is asked at its next login instead.
                for old, names in sorted(former.items()):
                    if name in names and old not in linked_now and old not in ADMIN_USER_IDS:
                        report["skipped"].append((old, name, "logged in before, not now: asked at its next login"))
                accounts._update(name, lambda a: a.__setitem__("data_merged", time.time()))
                report["accounts"] += 1
            except Exception:
                logger.exception("Shared data: merging account %s failed (tried again at the next start)", name)
    for tg, name, why in report["skipped"]:
        logger.warning("SHARED DATA left Telegram id %s alone (account %s): %s", tg, name, why)
    logger.warning("SHARED DATA migration: %d account(s) checked, %d Telegram folder(s) merged, %d left alone",
                   report["accounts"], report["moved"], len(report["skipped"]))
    return report


def _safety_backup() -> None:
    try:
        import backups
        if backups.configured():
            result = backups.run_backup("before-shared-data")
            logger.warning("SHARED DATA backup before migrating: %s (%d files)", result["key"], result["files"])
    except Exception:
        logger.exception("Shared data: the backup before migrating failed (the migration keeps spare copies itself)")


# ---------------------------------------------------------------------
# Asking at a login: data a Telegram account kept under its own id
# ---------------------------------------------------------------------

def _unmoved_summary(telegram_id: int) -> dict:
    """{"books": n, "files": n} still stored under this Telegram id (its subscription file aside)."""
    root = _user_path(telegram_id)
    out = {"books": 0, "files": 0}
    if not os.path.isdir(root):
        return out
    reg = _read_json(os.path.join(root, "library.json"))
    if isinstance(reg, dict):
        out["books"] = len(reg)
    for dirpath, dirnames, filenames in os.walk(root):
        if os.path.relpath(dirpath, root) == ".":
            dirnames[:] = [d for d in dirnames if d not in _SKIP_TOP and not d.startswith(("upload-", "split-", "."))]
        for fn in filenames:
            rel = os.path.relpath(os.path.join(dirpath, fn), root)
            if fn.endswith(".json") and not fn.startswith(".") and ".tmp" not in fn \
                    and rel not in _SKIP_FILES and rel not in ("library.json", "subscription.json"):
                out["files"] += 1
    return out


def offer_for(telegram_id: int, username: str) -> dict | None:
    """
    After a Telegram login: what this Telegram account still keeps under its
    own id (books, notes, ...) that it could bring into the account, or None
    (nothing there, an admin, already moved, or the person said no before).
    Nothing moves without the person pressing the button (accept_offer).
    """
    try:
        tg = int(telegram_id)
        if tg in ADMIN_USER_IDS or accounts.is_data_id(tg) or accounts.account_data_id(username) is None:
            return None
        moves = _load_moves()
        if str(tg) in moves["moved"] or str(tg) in moves.get("declined", {}):
            return None
        found = _unmoved_summary(tg)
        return found if (found["books"] or found["files"]) else None
    except Exception:
        logger.exception("Couldn't check %s for data to bring into %s", telegram_id, username)
        return None


def accept_offer(telegram_id: int, username: str) -> dict | None:
    """The person pressed "bring them in": only while this Telegram account is still logged in to that account."""
    acct, username = accounts.linked_account(int(telegram_id)), accounts.current_name(username)
    if not acct or acct["username"] != username:
        return None
    return adopt(int(telegram_id), username, carry_spend=False, consented=True)


def decline(telegram_id: int, username: str) -> None:
    """The person chose to keep them apart: not asked again; nothing moves."""
    with _lock:
        moves = _load_moves()
        moves.setdefault("declined", {})[str(int(telegram_id))] = {"username": username, "ts": time.time()}
        _write_json(_MOVES_PATH, moves)


def seed_on_login(telegram_id: int, username: str) -> None:
    """A first login: the account's data id starts with the person's language instead of English. Nothing else moves."""
    try:
        tg = int(telegram_id)
        dst = accounts.account_data_id(username)
        if dst is None or tg in ADMIN_USER_IDS or os.path.exists(subscriptions._sub_path(dst)):
            return
        if not os.path.exists(subscriptions._sub_path(tg)):
            return
        subscriptions.set_language(dst, subscriptions.get_status(tg).get("language") or "English")
    except Exception:
        logger.exception("Couldn't carry the language over on login (%s -> %s)", telegram_id, username)
