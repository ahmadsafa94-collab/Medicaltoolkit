"""
💾 Encrypted backups of everything that can't be rebuilt.

What goes in: every small state file under STORAGE_DIR -- accounts (names,
password hashes, sessions), subscriptions and credits, payments, the cost
ledger and usage statistics, each user's library lists, chapters, notes,
highlights, flashcards, quiz attempts and patients. What stays out: the
book PDFs (already in the bucket), search indexes, page text, covers and
other caches, which are rebuilt from the books.

The archive (tar.gz) is encrypted with BACKUP_KEY (a Fernet key) before it
leaves the process. Without that key a backup is unreadable -- keep a copy
of the key outside Railway (a password manager): if the Railway project is
lost, the key goes with it.

Where copies go:
- the books bucket, under backups/, every day; the last 30 days are kept,
  plus the first backup of each month for a year;
- the admin's Telegram chat, once a week (and on /backup).

Restore: /restore in the bot (admin). It takes a safety backup of the
current state first, writes the backup's files back over STORAGE_DIR and
restarts the service so every module reloads from disk. By hand:
    python backups.py restore FILE      (a downloaded .enc file)
"""

import asyncio
import datetime as dt
import io
import logging
import os
import sys
import tarfile
import threading

from cryptography.fernet import Fernet, InvalidToken

import book_store
from config import STORAGE_DIR

logger = logging.getLogger(__name__)

_KEY = os.environ.get("BACKUP_KEY", "").strip()
_PREFIX = "backups/"
_KEEP_DAYS = 30
_KEEP_MONTHS = 12
_MAX_FILE_BYTES = 50 * 1024**2   # a single state file bigger than this is a cache, not state
TELEGRAM_UPLOAD_LIMIT = 49 * 1024**2
TELEGRAM_DOWNLOAD_LIMIT = 20 * 1024**2

# Rebuilt from the books or simply caches: not worth backing up.
_SKIP_DIRS = {
    "qa_indexes", "pagetext", "_chapter_text", "_content_cache", "_covers", "_ai_cache",
    "_uploads", "_refused", "web_sources", "_backups", "lost+found",
}
_SKIP_SUBDIRS = {os.path.join("_admin", "ui_translations"), os.path.join("_admin", "ui_messages")}
_SKIP_EXT = (".pdf", ".npy", ".npz", ".png", ".jpg", ".jpeg", ".webp", ".apkg")

_lock = threading.Lock()


class BackupError(Exception):
    pass


def configured() -> bool:
    return bool(_KEY)


def _fernet() -> Fernet:
    if not _KEY:
        raise BackupError("BACKUP_KEY isn't set, so backups are off.")
    try:
        return Fernet(_KEY.encode("ascii"))
    except (ValueError, TypeError):
        raise BackupError("BACKUP_KEY isn't a valid key.")


def _wanted(rel: str, size: int) -> bool:
    parts = rel.split(os.sep)
    if parts[0] in _SKIP_DIRS or any(rel.startswith(d + os.sep) for d in _SKIP_SUBDIRS):
        return False
    name = parts[-1]
    if name.lower().endswith(_SKIP_EXT) or ".tmp" in name or name.startswith("."):
        return False
    return size <= _MAX_FILE_BYTES


def make_archive() -> tuple[bytes, int]:
    """(encrypted archive, number of files). Synchronous: run in a thread."""
    fernet = _fernet()
    root = os.path.realpath(STORAGE_DIR)
    buf = io.BytesIO()
    count = 0
    with _lock, tarfile.open(fileobj=buf, mode="w:gz", compresslevel=6) as tar:
        for dirpath, dirnames, filenames in os.walk(root):
            rel_dir = os.path.relpath(dirpath, root)
            if rel_dir != ".":
                top = rel_dir.split(os.sep)[0]
                if top in _SKIP_DIRS or rel_dir in _SKIP_SUBDIRS:
                    dirnames[:] = []
                    continue
            for fn in filenames:
                full = os.path.join(dirpath, fn)
                if os.path.islink(full) or not os.path.isfile(full):
                    continue
                rel = os.path.relpath(full, root)
                try:
                    size = os.path.getsize(full)
                    if not _wanted(rel, size):
                        continue
                    with open(full, "rb") as f:
                        data = f.read()
                except OSError:
                    continue  # removed while walking
                info = tarfile.TarInfo(rel)
                info.size = len(data)
                info.mtime = int(os.path.getmtime(full)) if os.path.exists(full) else 0
                info.mode = 0o600
                tar.addfile(info, io.BytesIO(data))
                count += 1
    return fernet.encrypt(buf.getvalue()), count


def restore_archive(blob: bytes) -> int:
    """
    Writes a backup's files back under STORAGE_DIR (overwriting those paths,
    leaving other files alone). Returns the number of files. The caller
    restarts the process afterwards. Synchronous: run in a thread.
    """
    try:
        raw = _fernet().decrypt(blob)
    except InvalidToken:
        raise BackupError("This backup can't be decrypted with the current BACKUP_KEY.")
    root = os.path.realpath(STORAGE_DIR)
    count = 0
    with _lock, tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tar:
        members = tar.getmembers()
        for m in members:
            target = os.path.realpath(os.path.join(root, m.name))
            if not m.isfile() or not target.startswith(root + os.sep):
                raise BackupError(f"Unsafe entry in the backup: {m.name[:80]}")
        for m in members:
            target = os.path.join(root, m.name)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            tmp = f"{target}.restore.tmp"
            with tar.extractfile(m) as src, open(tmp, "wb") as dst:
                dst.write(src.read())
            os.replace(tmp, target)
            count += 1
    return count


# ---------------------------------------------------------------------
# Bucket copies
# ---------------------------------------------------------------------

def _stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d_%H%M")


def upload(blob: bytes, label: str = "") -> str | None:
    """Puts a backup in the bucket; returns its key, or None without a bucket."""
    if not book_store.enabled():
        return None
    key = f"{_PREFIX}{_stamp()}{('_' + label) if label else ''}.tar.gz.enc"
    book_store._s3().put_object(Bucket=book_store.BUCKET, Key=key, Body=blob,
                                ContentType="application/octet-stream")
    return key


def list_bucket() -> list[dict]:
    """Backups in the bucket, newest first: [{key, size, when}]."""
    if not book_store.enabled():
        return []
    s3 = book_store._s3()
    out, token = [], None
    while True:
        kw = {"Bucket": book_store.BUCKET, "Prefix": _PREFIX}
        if token:
            kw["ContinuationToken"] = token
        page = s3.list_objects_v2(**kw)
        for o in page.get("Contents") or []:
            out.append({"key": o["Key"], "size": o["Size"], "when": o["LastModified"]})
        if not page.get("IsTruncated"):
            break
        token = page.get("NextContinuationToken")
    out.sort(key=lambda o: o["key"], reverse=True)
    return out


def download(key: str) -> bytes:
    if not key.startswith(_PREFIX) or ".." in key:
        raise BackupError("Not a backup.")
    return book_store._s3().get_object(Bucket=book_store.BUCKET, Key=key)["Body"].read()


def prune() -> int:
    """Keeps the last _KEEP_DAYS days, plus the first backup of each of the last _KEEP_MONTHS months."""
    items = list_bucket()
    now = dt.datetime.now(dt.timezone.utc)
    keep_months, removed = set(), 0
    for o in sorted(items, key=lambda o: o["key"]):  # oldest first: the month's first backup is kept
        name = o["key"][len(_PREFIX):]
        month = name[:7]
        age = (now - o["when"]).days
        if age <= _KEEP_DAYS:
            continue
        months_old = (now.year - int(name[:4])) * 12 + now.month - int(name[5:7]) if name[:4].isdigit() else 99
        if month not in keep_months and months_old <= _KEEP_MONTHS:
            keep_months.add(month)
            continue
        book_store._s3().delete_object(Bucket=book_store.BUCKET, Key=o["key"])
        removed += 1
    return removed


def run_backup(label: str = "") -> dict:
    """Makes a backup and stores it in the bucket. Synchronous: run in a thread."""
    blob, count = make_archive()
    key = upload(blob, label)
    if key is None:
        # No bucket: keep a few on the volume at least.
        folder = os.path.join(STORAGE_DIR, "_backups")
        os.makedirs(folder, exist_ok=True)
        key = os.path.join(folder, f"{_stamp()}{('_' + label) if label else ''}.tar.gz.enc")
        with open(key, "wb") as f:
            f.write(blob)
        for old in sorted(os.listdir(folder))[:-7]:
            os.remove(os.path.join(folder, old))
    else:
        try:
            prune()
        except Exception:
            logger.exception("Pruning old backups failed")
    return {"key": key, "files": count, "bytes": len(blob), "blob": blob}


# ---------------------------------------------------------------------
# Schedule
# ---------------------------------------------------------------------

_DAILY_HOUR_UTC = 2
_WEEKLY_TELEGRAM_DAY = 0   # Monday


async def send_to_admins(bot, result: dict, caption: str) -> None:
    from aiogram.types import BufferedInputFile
    from config import ADMIN_USER_IDS
    if result["bytes"] > TELEGRAM_UPLOAD_LIMIT:
        for admin in ADMIN_USER_IDS:
            await bot.send_message(admin, f"{caption}\nToo big for Telegram ({result['bytes'] // 1024**2} MB); "
                                          "it's in the bucket only.")
        return
    name = os.path.basename(result["key"]) if result["key"] else f"backup_{_stamp()}.tar.gz.enc"
    for admin in ADMIN_USER_IDS:
        try:
            await bot.send_document(admin, BufferedInputFile(result["blob"], filename=name), caption=caption)
        except Exception:
            logger.exception("Couldn't send the backup to admin %s", admin)


async def daily_loop(bot) -> None:
    """A backup every day at _DAILY_HOUR_UTC; on Mondays the admins also get it on Telegram."""
    if not configured():
        logger.warning("BACKUP_KEY isn't set: automatic backups are off")
        return
    while True:
        now = dt.datetime.now(dt.timezone.utc)
        nxt = now.replace(hour=_DAILY_HOUR_UTC, minute=7, second=0, microsecond=0)
        if nxt <= now:
            nxt += dt.timedelta(days=1)
        await asyncio.sleep((nxt - now).total_seconds())
        try:
            result = await asyncio.to_thread(run_backup)
            logger.info("Backup saved: %s (%d files, %d KB)", result["key"], result["files"], result["bytes"] // 1024)
            if nxt.weekday() == _WEEKLY_TELEGRAM_DAY:
                await send_to_admins(bot, result, f"💾 Weekly backup: {result['files']} files. "
                                                  "Keep this file; restore with /restore.")
        except Exception:
            logger.exception("Daily backup failed")
            try:
                import admin_log
                admin_log.record_error(sys.exc_info()[1], "Daily backup failed")
            except Exception:
                pass


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "restore":
        with open(sys.argv[2], "rb") as f:
            print(f"Restored {restore_archive(f.read())} files into {STORAGE_DIR}. Restart the service now.")
    elif len(sys.argv) == 2 and sys.argv[1] == "backup":
        r = run_backup("manual")
        print(f"Saved {r['key']} ({r['files']} files, {r['bytes'] // 1024} KB)")
    else:
        print("usage: python backups.py backup | restore FILE")
