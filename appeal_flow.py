"""
Appeals against the medical-books-only check (book_check.py), in Telegram.

  appeal:send:<id>   the customer's "Appeal" button under a refusal in chat
  appeal:ok:<id>     admin: approve -- the book goes onto the customer's shelf
  appeal:no:<id>     admin: keep it refused -- the file is deleted

Appeals from the mini app arrive through webapp_api and end up in
notify_admins() here too.
"""

import asyncio
import logging
import os

from aiogram import F, Router
from aiogram.types import CallbackQuery, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup

import book_check
import library
import accounts
import subscriptions
from bot_instance import bot
from config import ADMIN_USER_IDS
from paths import user_dir

logger = logging.getLogger(__name__)
router = Router(name="appeals")

_SEND_FILE_MAX_BYTES = 45 * 1024 * 1024  # bots can send files up to 50 MB


def appeal_button(rid: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🙋 Appeal: it is a medical book", callback_data=f"appeal:send:{rid}"),
    ]])


def refusal_text(record: dict) -> str:
    what = f" It looks like: {record['reason']}" if record.get("reason") else ""
    return (
        f"🚫 \"{record.get('title') or record.get('filename')}\" wasn't added: only medical books are allowed "
        f"in Medical Toolkit.{what}\n\nIf this is a medical book and the check got it wrong, tap Appeal and an "
        "admin will look at it."
    )


def _admin_kb(rid: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Approve: add it", callback_data=f"appeal:ok:{rid}"),
        InlineKeyboardButton(text="❌ Keep refused", callback_data=f"appeal:no:{rid}"),
    ]])


async def notify_admins(record: dict) -> None:
    """Send an appeal to every admin, with the book itself when it is small enough to attach."""
    try:
        chat = await bot.get_chat(accounts.chat_id_for(record["user_id"]) or 0)
        who = f"@{chat.username}" if chat.username else (chat.full_name or str(record["user_id"]))
    except Exception:
        who = str(record["user_id"])
    vol = f" (volume {record['volume']})" if record.get("volume") else ""
    text = (
        "🙋 Book appeal\n\n"
        f"From: {who} (id {record['user_id']})\n"
        f"Book: {record.get('title') or '?'}{vol}\n"
        f"File: {record.get('filename') or '?'} · {record.get('pages') or '?'} pages · "
        f"{(record.get('size') or 0) / 2**20:.0f} MB\n"
        f"The check saw: {record.get('subject') or '?'} -- {record.get('reason') or ''}\n"
        + (f"Customer's note: {record['note']}\n" if record.get("note") else "")
        + "\nApprove to put it on their shelf, or keep it refused."
    )
    path = None
    if (record.get("size") or 0) <= _SEND_FILE_MAX_BYTES:
        try:
            path = await asyncio.to_thread(book_check.book_store.ensure_local, record["path"])
            if not os.path.exists(path):
                path = None
        except Exception:
            path = None
    for admin_id in ADMIN_USER_IDS:
        try:
            if path:
                await bot.send_document(
                    admin_id, FSInputFile(path, filename=record.get("filename") or "book.pdf"),
                    caption=text[:1024], reply_markup=_admin_kb(record["id"]),
                )
            else:
                await bot.send_message(admin_id, text, reply_markup=_admin_kb(record["id"]))
        except Exception:
            logger.exception("Couldn't send a book appeal to admin %s", admin_id)


async def _approve(record: dict) -> str:
    """Put an approved book on the customer's shelf. Returns its title."""
    dest = await asyncio.to_thread(book_check.restore_to, record, os.path.join(user_dir(record["user_id"]), "library"))
    title = record.get("title") or os.path.splitext(record.get("filename") or "")[0] or "Untitled book"
    library.add_book(
        record["user_id"], title, dest, record.get("pages") or 0,
        source="chat" if record.get("source") == "chat" else "shelf",
        series=record.get("series"), volume=record.get("volume"),
    )
    return title


@router.callback_query(F.data.startswith("appeal:send:"))
async def on_customer_appeal(callback: CallbackQuery):
    rid = callback.data.split(":", 2)[2]
    try:
        record = book_check.appeal(accounts.data_uid(callback.from_user.id), rid)
    except book_check.AppealError as e:
        await callback.answer(str(e), show_alert=True)
        return
    await callback.answer("Sent for review.")
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer("🙋 Sent for review. You'll get a message here once an admin has checked the book.")
    except Exception:
        pass
    await notify_admins(record)


@router.callback_query(F.data.startswith(("appeal:ok:", "appeal:no:")))
async def on_admin_decision(callback: CallbackQuery):
    if not subscriptions.is_admin(callback.from_user.id):
        await callback.answer("Admins only.", show_alert=True)
        return
    _, action, rid = callback.data.split(":", 2)
    approve = action == "ok"
    try:
        record = book_check.decide(rid, approve, callback.from_user.id)
    except book_check.AppealError as e:
        await callback.answer(str(e), show_alert=True)
        return
    name = record.get("title") or record.get("filename") or "the book"
    if approve:
        try:
            name = await _approve(record)
        except Exception as e:
            logger.exception("Couldn't add approved appeal %s", rid)
            book_check.reopen(rid)  # still open: Approve can be tapped again
            await callback.answer("Adding the book failed, so the appeal is still open. Try again; details are in the logs.", show_alert=True)
            return
        customer_text = (
            f"✅ Good news: your appeal was accepted. \"{name}\" is now on your shelf (📚 Book Shelf)."
        )
        verdict = "✅ Approved: added to their shelf."
    else:
        customer_text = (
            f"After review, \"{name}\" wasn't accepted: Medical Toolkit only takes medical books. "
            "Sorry about that."
        )
        verdict = "❌ Kept refused: the file was deleted."
    await callback.answer("Done.")
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.reply(f"{verdict} (by {callback.from_user.full_name})")
    except Exception:
        pass
    try:
        chat_id = accounts.chat_id_for(record["user_id"])  # the record is kept under the data id
        if chat_id is not None:
            await bot.send_message(chat_id, customer_text)
    except Exception:
        logger.exception("Couldn't tell user %s about their appeal", record["user_id"])
