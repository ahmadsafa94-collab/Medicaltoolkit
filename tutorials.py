"""The tutorial videos (site/videos/): on the website's "How it works" pages (build_howto.py) and in the Toolkit's
Telegram channel (owner, 28 Dec 2026).

The bot sets the channel up itself, once, when an admin makes it an administrator there: the logo as its picture, its
info, a pinned message about the app, then the videos in order. For that it needs "Change channel info", "Post messages"
and "Edit messages" (Telegram asks for the last one to pin). What was sent is kept in _admin/tutorial_posts.json, so a restart goes on where it stopped and nothing
is posted twice. /posttutorials (admins only) goes on after a problem, or names the channel: /posttutorials @name."""
import asyncio
import hashlib
import json
import logging
import os
import re

from aiogram import Bot, Router
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject
from aiogram.types import (ChatMemberUpdated, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions,
                           Message)

import subscriptions
from config import ADMIN_USER_IDS, STORAGE_DIR

logger = logging.getLogger(__name__)
router = Router(name="tutorials")
VIDEO_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "site", "videos")
_STATE = os.path.join(STORAGE_DIR, "_admin", "tutorial_posts.json")
PAUSE_SECONDS = 3
CHANNEL = "@medical_toolkit"   # the Toolkit's channel (owner, 28 Dec 2026)
_lock = asyncio.Lock()
_tasks: set = set()

# (file, seconds, caption): the order in the channel. Adding, reading and highlighting are one video there; a video added at the end is
# posted, and linked in the introduction, when the bot next starts. buy-a-plan is only in the channel.
POSTS = [
    ("getting-started", 44, "1. Getting started 🩺\nTry it free for 3 days, no sign-up. See where everything is and how to log in."),
    ("add-read-highlight", 134, "2. Add, read and highlight your books 📚\nUpload a PDF (with a plan), search it, highlight, bookmark and write notes."),
    ("ask-your-books", 47, "3. Ask your books 💬\nAsk in your own words and see the exact passage and page behind the answer."),
    ("summaries", 37, "4. Summaries 📝\nTurn a chapter into its key points and save them as a PDF."),
    ("quizzes", 46, "5. Quizzes ✅\nChoose the chapters, difficulty and number of questions. Every answer is explained."),
    ("flashcards", 47, "6. Flashcards 🗂\nMake a deck from any chapter. Hard cards come back sooner. Export to Anki or PDF."),
    ("patient-case-practice", 59, "7. Patient case practice 🧑‍⚕️\nTake the history, examine, order tests, then get a score and what you missed."),
    ("drug-interactions", 51, "8. Drug interactions 💊\nCheck several drugs at once, with the most serious interactions on top."),
    ("patient-drug-lists", 51, "9. Patients' drug lists 📋\nAdd a patient's drugs and alerts appear by themselves."),
    ("calculators", 55, "10. Calculators 🧮\nScores and kidney function, with what the result means and its source."),
    ("drug-lookup", 56, "11. Drug LookUp 🔎\nRead the full monograph, or ask about a dose in your own words."),
    ("buy-a-plan", 70, "12. Buy a plan and pay 💳\nChoose Basic, Pro or Max, pay by card, crypto, a transfer app or your country's method, "
                      "then send your receipt. Plans start at $5 a month."),
]
LINK = "\n👉 medicaltoolkit.app"
LOGO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "branding", "medical-toolkit-avatar-640.png")
ABOUT = ("Study and reference app for medical students and doctors: ask your books, summaries, quizzes, flashcards, patient "
         "cases, drug interactions and 53 calculators.\n🌐 medicaltoolkit.app\n🤖 t.me/Medicaltoolkit_bot")   # 255 at most
# The pinned first message. {file|words} is a link to that video's post in the channel (owner, 28 Dec 2026).
INTRO = """<b>🩺 Welcome to Medical Toolkit</b>
The study and reference app for medical students and doctors. Use it in Telegram, or in any browser.

👇 <b>Tap any feature to watch how it works.</b>
• {getting-started|Getting started}: your first minute in the app

<b>📚 Learn from your books</b>
• {add-read-highlight|Read and highlight}: add your books, search them, take notes
• {ask-your-books|Ask AI}: answers from the books, with the exact page
• {summaries|Summaries}: a chapter's key points in a minute
• {quizzes|Quizzes}: every answer explained
• {flashcards|Flashcards}: spaced repetition and Anki export
• {patient-case-practice|Patient cases}: practise on virtual patients, with scored feedback

<b>💊 Look it up at work</b>
• {drug-interactions|Drug interactions}: up to 15 drugs, graded by severity
• {drug-lookup|Drug LookUp}: full monographs, or ask about a dose
• {patient-drug-lists|Patient drug lists}: interaction and kidney-dose alerts (beta)
• {calculators|53 clinical calculators}: with what the result means

🎁 <b>Try it free for 3 days.</b> No payment, no sign-up.
💳 <b>Plans starting at $5</b> a month. {buy-a-plan|Watch how to buy and pay}

🌐 Website: https://medicaltoolkit.app
🤖 Telegram bot: @Medicaltoolkit_bot

<i>For study and reference. It doesn't replace your clinical judgement.</i>"""
INTRO_BUTTONS = (("🌐 Open the website", "https://medicaltoolkit.app"),
                 ("🤖 Open the Telegram bot", "https://t.me/Medicaltoolkit_bot?start=channel"),
                 ("💬 Contact us", "https://t.me/uptodate_admin"))


def _intro(sent: dict) -> str:
    """The introduction, each feature linked to its video once that is posted."""
    def link(m):
        name, words = m.group(1), m.group(2)
        return f'<a href="https://t.me/{CHANNEL.lstrip("@")}/{sent[name]}">{words}</a>' if name in sent else words
    return re.sub(r"\{([\w-]+)\|([^}]+)\}", link, INTRO)


def _intro_mark(sent: dict) -> str:
    return hashlib.sha256((_intro(sent) + repr(INTRO_BUTTONS)).encode()).hexdigest()[:16]


def _intro_options() -> dict:
    return {"parse_mode": "HTML", "link_preview_options": LinkPreviewOptions(is_disabled=True),
            "reply_markup": InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=t, url=u)] for t, u in INTRO_BUTTONS])}


async def _update_intro(bot: Bot, state: dict) -> bool:
    """Edits the pinned message when its text, links or buttons here are newer than what is in the channel."""
    sent = state["sent"]
    if state.get("intro_mark") == _intro_mark(sent):
        return True
    try:
        await bot.edit_message_text(_intro(sent), chat_id=state["chat_id"], message_id=sent["_intro"], **_intro_options())
    except TelegramAPIError as e:
        if "message is not modified" not in str(e):
            logger.warning("The channel's introduction wasn't updated: %s", e)
            return False
    state["intro_mark"] = _intro_mark(sent)
    await asyncio.to_thread(_save, state)
    logger.info("The channel's introduction is up to date")
    return True


# what the bot needs in the channel: (Telegram's name for it, the switch's name)
RIGHTS = (("can_post_messages", "Post messages"), ("can_change_info", "Change channel info"), ("can_edit_messages", "Edit messages"))


def _load() -> dict:
    try:
        with open(_STATE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(state: dict) -> None:
    os.makedirs(os.path.dirname(_STATE), exist_ok=True)
    with open(_STATE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(_STATE + ".tmp", _STATE)


def _done(state: dict) -> bool:
    return all(key in state.get("sent", {}) for key in ("_photo", "_about", "_intro", "_pin", *(p[0] for p in POSTS)))


async def _set_up(bot: Bot, chat: int, sent: dict, save) -> list[str]:
    """The picture, the info, then the pinned introduction. Returns what couldn't be done; only the introduction must be."""
    missed = []
    for step, what, call in (
            ("_photo", "the picture", lambda: bot.set_chat_photo(chat, FSInputFile(LOGO))),
            ("_about", "the info", lambda: bot.set_chat_description(chat, ABOUT))):
        if step not in sent:
            try:
                await call()
                sent[step] = 1
                await save()
            except TelegramAPIError as e:
                logger.warning("Channel setup, %s: %s", step, e)
                missed.append(what)
    if "_intro" not in sent:
        m = await bot.send_message(chat, _intro(sent), **_intro_options())
        sent["_intro"] = m.message_id
        await save()
    if "_pin" not in sent:
        try:
            await bot.pin_chat_message(chat, sent["_intro"], disable_notification=True)
            sent["_pin"] = 1
            await save()
        except TelegramAPIError as e:
            logger.warning("Channel setup, pin: %s", e)
            missed.append("pinning the first message")
    return missed


async def post_all(bot: Bot) -> str:
    """Sets the channel up and posts what isn't there yet. Returns what to tell the admin."""
    async with _lock:
        state = _load()
        if not state.get("chat_id"):
            return "Make me an administrator of the channel first."
        chat, sent, title = state["chat_id"], state.setdefault("sent", {}), state.get("title") or "the channel"
        if _done(state):
            return f"The introduction and the tutorial videos are already in {title}."

        async def save():
            await asyncio.to_thread(_save, state)

        try:
            missed = await _set_up(bot, chat, sent, save)
        except TelegramAPIError as e:
            logger.exception("The channel's first message wasn't posted")
            return _stopped(sent, str(e))
        for name, seconds, caption in POSTS:
            if name in sent:
                continue
            for attempt in (1, 2):
                try:
                    m = await bot.send_video(
                        chat, FSInputFile(os.path.join(VIDEO_DIR, name + ".mp4")), caption=caption + LINK, parse_mode=None,
                        duration=seconds, width=1080, height=1920, supports_streaming=True,
                        thumbnail=FSInputFile(os.path.join(VIDEO_DIR, name + ".jpg")),
                        disable_notification=True, request_timeout=300)
                    break
                except TelegramRetryAfter as e:
                    if attempt == 2:
                        return _stopped(sent, "Telegram asks to slow down")
                    await asyncio.sleep(e.retry_after + 1)
                except (TelegramAPIError, OSError) as e:   # a lost connection may still have delivered it: never sent again unasked
                    logger.exception("Tutorial video %s wasn't posted", name)
                    return _stopped(sent, str(e))
            sent[name] = m.message_id
            await save()
            logger.info("Tutorial video posted: %s", name)
            await asyncio.sleep(PAUSE_SECONDS)
        if not await _update_intro(bot, state):   # now that every video has its place: the links to them
            missed.append("the links in the first message")
        logger.info("CHANNEL READY: introduction and %d videos; not done: %s", len(POSTS), missed or "nothing")
        note = ""
        if missed:
            note = "\n⚠️ Not done: " + ", ".join(missed) + ". Turn that right on for me and send /posttutorials, or do it yourself."
        return f"✅ {title} is ready: the introduction and all {len(POSTS)} tutorial videos are posted, in order.{note}"


def _stopped(sent: dict, why: str) -> str:
    count = sum(p[0] in sent for p in POSTS)
    return (f"⚠️ I stopped after {count} of {len(POSTS)} videos: {why}\nCheck the last post in the channel, then send "
            "/posttutorials to go on.")


async def _run(bot: Bot, admin_id: int | None) -> None:
    try:
        text = await post_all(bot)
    except Exception:
        logger.exception("Posting the tutorial videos failed")
        text = "⚠️ Something went wrong while posting the videos. Send /posttutorials to go on."
    for to in ([admin_id] if admin_id else sorted(ADMIN_USER_IDS)):   # started without a tap: every admin hears it
        try:
            await bot.send_message(to, text, parse_mode=None)
        except TelegramAPIError as e:
            logger.info("Couldn't tell the admin about the tutorial videos: %s", e)


def _start(bot: Bot, admin_id: int | None) -> None:
    task = asyncio.create_task(_run(bot, admin_id))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def resume(bot: Bot) -> None:
    """At the start: goes on with a series that a restart cut short, begins it if the bot is already in the channel, and
    keeps the pinned introduction as it is written here."""
    task = asyncio.create_task(_resume(bot))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _resume(bot: Bot) -> None:
    state = _load()
    if _done(state):
        async with _lock:
            await _update_intro(bot, state)
        return
    if not state.get("chat_id"):
        try:
            chat = await bot.get_chat(CHANNEL)
            me = await bot.get_chat_member(chat.id, bot.id)
        except (TelegramAPIError, OSError) as e:
            logger.warning("Channel %s: not reachable yet: %s", CHANNEL, e)
            return
        missing = _missing(me)
        logger.info("Channel %s: the bot is %s there, missing rights: %s", CHANNEL, me.status, missing or "none")
        if chat.type != "channel" or missing or not _set_channel(chat, None):
            return
    await _run(bot, _load().get("admin_id"))


def _missing(member) -> list[str]:
    """The rights the bot still needs in the channel, by the name of their switch."""
    return [label for right, label in RIGHTS if member.status != "administrator" or not getattr(member, right, False)]


def _set_channel(chat, admin_id: int | None) -> bool:
    """The channel of the series. Another channel is taken only while nothing was posted yet."""
    state = _load()
    if state.get("sent") and state.get("chat_id") != chat.id:
        return False
    state.update(chat_id=chat.id, title=chat.title, admin_id=admin_id)
    _save(state)
    return True


@router.my_chat_member()
async def added_to_channel(event: ChatMemberUpdated, bot: Bot):
    """An admin made the bot an administrator of a channel (anyone else's channel is none of its business)."""
    if event.chat.type != "channel" or not event.from_user or not subscriptions.is_admin(event.from_user.id):
        logger.info("Added to the %s %r by someone who isn't an admin here: nothing done", event.chat.type, event.chat.title)
        return
    if event.new_chat_member.status != "administrator":
        return
    logger.info("Administrator of the channel %r", event.chat.title)
    missing = _missing(event.new_chat_member)
    if missing:
        await bot.send_message(event.from_user.id, f"I'm in the channel, but I still need: {', '.join(missing)}. Turn that on for me in "
                               "the channel's administrators and I'll set it up and post the videos.", parse_mode=None)
        return
    if _done(_load()) or not _set_channel(event.chat, event.from_user.id):
        return
    _start(bot, event.from_user.id)


@router.message(Command("posttutorials"))
async def cmd_post_tutorials(message: Message, command: CommandObject, bot: Bot):
    if not message.from_user or not subscriptions.is_admin(message.from_user.id):
        return
    if command.args:
        name = "@" + command.args.strip().removeprefix("https://t.me/").lstrip("@")
        try:
            chat = await bot.get_chat(name)
        except TelegramAPIError as e:
            await message.answer(f"I can't open {name}: {e.message}. Add me there as an administrator.", parse_mode=None)
            return
        if chat.type != "channel" or not _set_channel(chat, message.from_user.id):
            await message.answer("The tutorial videos go to one channel only, and they were already started in another.", parse_mode=None)
            return
    await message.answer("On it. I'll write here when the channel is ready.")
    _start(bot, message.from_user.id)
