"""
Medical Student Toolkit Bot -- Step 1: AI-powered PDF chapter splitting.

Run with:
    python bot.py

Requires a .env file (see .env.example) with:
    TELEGRAM_BOT_TOKEN=...
    ANTHROPIC_API_KEY=...
"""

import book_store
import asyncio
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import time

import uvicorn
from aiogram import Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.exceptions import TelegramBadRequest, TelegramAPIError
from aiogram.types import (
    ErrorEvent,
    Message,
    InlineQuery,
    InlineQueryResultArticle,
    InputTextMessageContent,
    CallbackQuery,
    BufferedInputFile,
    FSInputFile,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    WebAppInfo,
    MenuButtonWebApp,
    MenuButtonDefault,
)

from config import (
    STORAGE_DIR,
    MAX_SHELF_UPLOAD_BYTES,
    MAX_UPLOAD_BYTES,
    PDF_PROCESSING_TIMEOUT_SECONDS,
    QA_INDEXING_TIMEOUT_SECONDS,
    scaled_timeout,
    WEBAPP_URL,
    PORT,
    SUPPORT_ADMIN_USERNAME,
)
from pdf_processor import process_pdf, ChapterDetectionError, count_pages, compute_chapter_ranges, open_check
from paths import user_dir, safe_pdf_filename, unique_path
import drug_lookup
from drug_lookup import (
    lookup_drug,
    format_drug_info,
    format_section,
    format_pregnancy_lactation,
    available_sections,
    search_drug_names,
    DrugNotFoundError,
    DrugLookupRateLimitedError,
)
from keyboards import (
    open_app_kb,
    remove_fixed_keyboard,
    cancel_kb,
    ButtonText,
    main_menu_kb,
    drug_search_inline_kb,
    drug_sections_kb,
    drug_suggestion_kb,
    recent_list_kb,
    make_searchable_kb,
    study_tools_kb,
    drugs_info_kb,
    BTN_SHELF,
    BTN_MY_PLAN,
    BTN_LANGUAGE,
    BTN_STUDY_TOOLS,
    BTN_DRUGS_INFO,
    BTN_CALCULATORS,
    BTN_ADMIN,
    BTN_FEEDBACK,
    BTN_SUPPORT,
)
from telegram_helpers import md, md_bold, send_long_text, send_documents_safely, send_table_entries
from renal_flow import register_renal_handlers
from calc_flow import register_calc_handlers, cmd_calculators
from interaction_flow import register_interaction_handlers, cmd_interactions
from chapter_flow import register_chapter_handlers, build_chapter_ai_kb
from book_qa_flow import register_book_qa_handlers, show_book_picker
import admin_flow
import admin_log
import book_requests
import customer_flow
import drug_qa_flow
import flashcard_flow
import flashcards
import glossary
import health_check
import shared_library
import webapp_api
import library
import message_translation
import name_resolver
import notes_flow
import ui_text
import pdf_export
import session_cache
import accounts
import subscriptions
import cost_ledger
import user_history
from bot_instance import bot

from webapp_api import app as webapp_app

logging.basicConfig(level=logging.INFO)
# httpx logs every request URL at INFO -- including openFDA's ?api_key=...
logging.getLogger("httpx").setLevel(logging.WARNING)
# pdfminer warns once per odd colour operator: thousands a second on some
# books, which hit Railway's log rate limit and slowed the reading itself.
logging.getLogger("pdfminer").setLevel(logging.ERROR)
logger = logging.getLogger(__name__)

dp = Dispatcher()


@dp.update.outer_middleware()
async def _block_gate(handler, event, data):
    """
    Enforce the admin panel's 🚫 Block. It used to set a flag nothing ever
    read, so a blocked user kept full use of the bot. A blocked user's
    updates are dropped here, before any handler runs; a button tap is
    still answered (otherwise Telegram shows a spinner indefinitely). Admins are never
    blocked, so an accidental self-block can't lock anyone out of /admin.
    """
    user = data.get("event_from_user")
    acting = None
    if user is not None:
        # The id this person's data and spending are kept under: their
        # account's data id when logged in, else their Telegram id.
        acting = accounts.data_uid(user.id)
        cost_ledger.current_user.set(acting)  # AI calls while handling this update are charged to them
    if user is None or subscriptions.is_admin(user.id) or not (
        subscriptions.is_blocked(user.id) or (acting != user.id and subscriptions.is_blocked(acting))
    ):
        return await handler(event, data)
    try:
        if event.callback_query is not None:
            await event.callback_query.answer("Your access to this bot has been suspended.", show_alert=True)
        elif event.message is not None and event.message.text and event.message.text.startswith("/start"):
            await event.message.answer("Your access to this bot has been suspended.")
    except Exception:
        logger.exception("Couldn't notify blocked user %s", user.id)
    return None

# Everything the user sees leaves in their chosen language -- one
# interception point rather than a translate() call at hundreds of send
# sites. install() rewrites outgoing requests; install_dispatcher() records
# whose update is being handled, which is the only way a callback-query
# toast (it names no chat) can know which language to use. See
# message_translation.py.
message_translation.install(bot)
message_translation.install_dispatcher(dp)


class SplitStates(StatesGroup):
    """FSM state for the ✂️ PDF Splitter (Study Tools) button -- see handle_study_pdfsplit/handle_pdf_split_only below."""

    awaiting_pdf = State()

# The "Calculate dose by renal function" conversation (multi-step eGFR/CrCl
# calculator) lives in its own module since it's a self-contained FSM flow --
# see renal_flow.py for why it never asserts a specific dose itself.
register_renal_handlers(dp)

# The general clinical-calculator menu (BMI/BSA, corrected labs, MELD, etc.)
# -- see calc_flow.py for the generic declarative FSM engine driving all of them.
register_calc_handlers(dp)

# The multi-drug interaction checker -- see interaction_flow.py.
register_interaction_handlers(dp)

# On-demand "Summarize" / "Quiz me" buttons attached to split chapter PDFs --
# see chapter_flow.py and chapter_ai.py.
register_chapter_handlers(dp)

# "Ask my book" semantic Q&A (Voyage embeddings + Claude) -- see book_qa_flow.py.
register_book_qa_handlers(dp)

# Admin panel (stats/subs/cost/broadcast/test/errors) -- see admin_flow.py.
admin_flow.register_admin_handlers(dp)

# Customer "My Plan" panel: plan and usage, buying in the sales bot
# language -- see customer_flow.py.
customer_flow.register_customer_handlers(dp)

# Drugs Info -> Drug LookUp (free-form Q&A grounded in a single drug's FDA
# label -- also reachable straight from a /dose lookup's section menu)
# -- see drug_qa_flow.py.
drug_qa_flow.register_drug_qa_handlers(dp)

# Study Tools -> Flashcards (SM-2 spaced repetition + Anki .apkg export) --
# see flashcard_flow.py.
flashcard_flow.register_flashcard_handlers(dp)

# Study Tools -> My Notes (personal note-taking synced to bookmarks) --
# see notes_flow.py.
notes_flow.register_notes_handlers(dp)

# Medical-books-only check: the customer's Appeal button and the admins'
# Approve / Keep refused -- see appeal_flow.py and book_check.py.
import appeal_flow  # noqa: E402
import book_check  # noqa: E402
import book_dupes  # noqa: E402

dp.include_router(appeal_flow.router)

# 🔐 The owner's admin panel's 🔒 Lock Telegram admin (panel_link.py): the admin panel and the appeal decisions refuse
# the admin while it is on.
import panel_link  # noqa: E402

panel_link.install_aiogram(admin_flow.router, appeal_flow.router)


def install_panel_lock_on_dp() -> None:
    """The admin handlers registered on dp itself (defined further down this file) behind the same lock; and 📥 the
    panel's Inbox (every send of the shared Bot, and which updates are an admin's own)."""
    panel_link.install_aiogram(dp=dp, dp_handlers=(btn_admin, handle_shared_pdf_document, handle_book_delivery_document,
                                                   handle_restore_file))
    panel_link.install_inbox(bot, dp)
    import visits
    visits.install_bot(dp)   # 📊 which bot features people use (the admin panel's Toolkit card)

# Last of all: a button nothing above recognises -- typically one whose
# conversation state was lost in a restart -- is answered instead of
# leaving Telegram's spinner going with no reply.
_expired_buttons = Router(name="expired-buttons")


@_expired_buttons.callback_query()
async def _expired_button(callback: CallbackQuery):
    await callback.answer("This button has expired. Please open the menu again.")


dp.include_router(_expired_buttons)


def _update_summary(update) -> str:
    """Who did what, in one short line -- the full Update repr is thousands of characters of None fields."""
    if update.message:
        m = update.message
        what = m.text or m.caption or ("document " + (m.document.file_name or "") if m.document else "message")
        return f"user {m.from_user.id if m.from_user else '?'} sent: {what[:120]}"
    if update.callback_query:
        return f"user {update.callback_query.from_user.id} tapped: {update.callback_query.data}"
    return f"update {update.update_id} ({update.event_type})"


@dp.errors()
async def global_error_handler(error: ErrorEvent):
    """
    Last-resort safety net: logs the FULL traceback for any exception that
    escapes an individual handler, so a bug never just silently disappears
    with 'nothing happens' and no trace in the logs. Also feeds admin_log's
    small durable ring-buffer so an admin can see the same thing from inside
    the bot chat (🛠 Admin Panel -> Recent errors) without needing Railway
    log access.
    """
    # aiogram 3 hands an error handler ONE ErrorEvent (.update, .exception).
    # This used to take (event, exception), so it raised a TypeError of its
    # own every time and no handler crash ever reached the log or 🪵 Recent
    # errors properly.
    event, exception = error.update, error.exception
    logger.error("Unhandled exception in update %s", event.update_id, exc_info=exception)
    try:
        admin_log.record_error(exception, context=_update_summary(event))
    except Exception:
        logger.exception("Failed to record error to admin_log (non-fatal)")
    return True  # mark as handled so aiogram doesn't re-raise


# user_dir() and safe_pdf_filename() now live in paths.py -- webapp_api.py
# (the Book Shelf mini app's backend) needs the exact same logic, and
# importing it from here would create a circular import (bot.py imports
# webapp_api.py to run its server alongside the polling loop).


@dp.message(Command("start"))
async def cmd_start(message: Message):
    """
    Deliberately short: this used to print a full "Commands:" text list,
    which duplicated (and could drift out of sync with) the persistent
    keyboard below -- every one of those commands now has a button here
    instead, so the keyboard itself IS the menu. /help still has the full
    rundown for anyone who wants the details on what each button does.

    Also records this user in the global index (touch_user -- captures
    their @username too, which subscriptions._save() alone never does).
    """
    user_id = message.from_user.id
    subscriptions.touch_user(user_id, message.from_user.username)
    # A deep link's payload ("/start gift" from the shop's iMD gift message, or any other) changes nothing here:
    # everyone gets the same welcome; it is only logged.
    payload = (message.text or "").split(maxsplit=1)[1:]
    if payload:
        logger.info("start: %s opened the bot from a link (%s)", user_id, payload[0][:64])

    import promos
    # Someone not paying (new, on free days, or a guest) gets what they get and three things to try
    # (promos.start_text; owner, 20 Dec 2026); paying users and the admin the usual welcome.
    sales_text = await asyncio.to_thread(promos.start_text, user_id)
    text = sales_text or (
        "Welcome to the Medical Toolkit bot 👋\n\n"
        "I am an AI based Bot designed to help you study for your Medical exams or manage your "
        "patients clinically.\n\n"
        "Lets Go."
    )
    # The bot shows only the mini app: no fixed keyboard at the bottom (an
    # old one is taken away), just the button that opens the app -- the menu
    # button next to the message box opens it too.
    await remove_fixed_keyboard(message)
    keyboard = open_app_kb(WEBAPP_URL, is_admin=subscriptions.is_admin(user_id),
                           **({"label": "📚 Open app"} if sales_text else {}))
    await _send_welcome(message, text, keyboard)
    # 🎁 the free trial / a waiting iMD bonus starts at the first use (promos.py); its message follows the welcome
    await promos.visit_and_tell(bot, user_id)


# The welcome animation (branding/welcome.mp4: the logo's case opens and the
# books, a capsule and a stethoscope land in front of it). Sent as an MP4
# "animation" -- what Telegram turns every GIF into anyway, at a fraction of
# the size. Uploaded once per process; after that Telegram's file_id is reused.
_WELCOME_ANIMATION = os.path.join(os.path.dirname(os.path.abspath(__file__)), "branding", "welcome.mp4")
_welcome_file_id: str | None = None


BOT_DISPLAY_NAME = "Medical Toolkit"


async def _sync_bot_profile() -> None:
    """
    The bot's public name, and its descriptions, follow the app's name
    without a trip to @BotFather. Only changed when they differ (Telegram
    rate-limits these calls), and an old name inside the descriptions is
    replaced in place, keeping the rest of the text.
    """
    try:
        if (await bot.get_my_name()).name != BOT_DISPLAY_NAME:
            await bot.set_my_name(name=BOT_DISPLAY_NAME)
            logger.info("Bot name set to %r", BOT_DISPLAY_NAME)
        # The descriptions (shown before someone presses Start, and on the bot's profile) lead with the free trial
        # (owner, 20 Dec 2026): set once, only when they differ.
        import promos
        desc = (await bot.get_my_description()).description or ""
        short = (await bot.get_my_short_description()).short_description or ""
        if desc != promos.BOT_DESCRIPTION:
            await bot.set_my_description(description=promos.BOT_DESCRIPTION)
            logger.info("Bot description updated")
        if short != promos.BOT_SHORT_DESCRIPTION:
            await bot.set_my_short_description(short_description=promos.BOT_SHORT_DESCRIPTION)
            logger.info("Bot short description updated")
    except Exception:
        logger.exception("Couldn't update the bot's name/description (non-fatal)")


async def _send_welcome(message: Message, text: str, keyboard) -> None:
    global _welcome_file_id
    if os.path.exists(_WELCOME_ANIMATION):
        try:
            sent = await message.answer_animation(
                animation=_welcome_file_id or FSInputFile(_WELCOME_ANIMATION, filename="welcome.mp4"),
                caption=text,
                width=640,
                height=640,
                reply_markup=keyboard,
            )
            if sent.animation:
                _welcome_file_id = sent.animation.file_id
            return
        except Exception:
            # A stale file_id or a failed upload must never cost a user the
            # welcome and the menu keyboard: fall back to the plain text.
            logger.exception("Welcome animation failed; sending text only")
            _welcome_file_id = None
    await message.answer(text, reply_markup=keyboard)


@dp.message(ButtonText(BTN_SHELF))
async def open_book_shelf(message: Message):
    """
    Sends a fresh message with an INLINE web_app button rather than opening
    the Mini App directly off this reply-keyboard tap. This is a deliberate
    workaround, not a style choice: a web_app attached straight to a
    ReplyKeyboardMarkup button was confirmed in production to hand Telegram
    an empty initData on Android (Telegram 9.6), while a web_app attached to
    an inline button on an actual message works correctly -- both are
    documented launch mechanisms, but only the message-attached one has been
    verified end-to-end with a real signed initData reaching webapp_auth.
    See keyboards.py's main_menu_kb docstring for the full story.
    """
    if not WEBAPP_URL:
        await message.answer("Book Shelf isn't configured on this deployment yet.")
        return
    await message.answer(
        "📚 Tap below to open your Book Shelf.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="📚 Open Book Shelf", web_app=WebAppInfo(url=WEBAPP_URL))]]
        ),
    )


@dp.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer(
        "Just send a .pdf file as a document (not a photo) and I'll:\n"
        "1. Read it\n"
        "2. Find the chapter boundaries with AI\n"
        "3. Send you back one PDF per chapter, each with '📝 Summarize' and "
        "'❓ Quiz me' buttons for an on-demand AI study aid on that chapter "
        "(generated only if you tap the button -- always check it against "
        "the actual chapter text, it can contain errors)\n"
        "4. Offer a '🔍 Make this book searchable' button -- tap it and I'll "
        "index the whole book so you can ask it questions in plain language "
        "(like NotebookLM) via /ask or the 💬 Ask My Books button, with every "
        "answer citing the page number(s) it came from\n\n"
        "Note: very large or very complex PDFs can take a while to process; "
        "if reading/chapter-detection takes too long the bot will tell you "
        "instead of hanging silently.\n\n"
        "📚 Book Shelf - opens a mini app with every book you've uploaded (from chat or from the mini app "
        "itself) laid out on a shelf. From there you can read a book with a built-in viewer, divide it into "
        "chapters, summarize the whole book or one chapter, ask it AI questions, and build a custom quiz "
        "(pick chapters, difficulty, and up to 30 questions) -- all without leaving Telegram.\n\n"
        "💬 Ask (tab inside Book Shelf) - tick several books at once -- your own, plus the specialty "
        "libraries (e.g. Psychiatry) that come with a plan -- and ask one question across all of them. "
        "Each answer names the book and page it came from.\n\n"
        "/ask - pick one of your previously-indexed books and ask it "
        "questions freely, one after another, until /cancel. Answers are "
        "generated only from that book's actual text, with page citations -- "
        "always worth a quick sanity check against the source.\n\n"
        "/dose <drug name> - looks up a drug in the FDA label database, "
        "then shows buttons so you can pick exactly which section you want "
        "(Dosage, Contraindications, Interactions, etc.) instead of one huge "
        "wall of text. Reference only, not a substitute for a current "
        "formulary.\n\n"
        "/calculators - a menu of standard clinical calculators (BMI/BSA, "
        "corrected calcium & sodium, anion gap, maintenance IV fluids, QTc, "
        "MELD/MELD-Na/MELD 3.0, CHA₂DS₂-VASc, Wells' criteria for PE and DVT). "
        "Every one uses an exact published formula -- the bot never applies "
        "clinical judgment on top of the number it calculates.\n\n"
        "/interactions - add as many drugs as you want, then check every pair "
        "against a database built from FDA prescribing-label text: severity, "
        "what to do, the probable mechanism and the source. It also covers drug "
        "classes and shared mechanisms, but \"no interaction found\" is never "
        "proof of safety.\n\n"
        "/pregnancy <drug name> - shortcut straight to a drug's Pregnancy and "
        "Nursing/Lactation label sections, skipping the section menu.\n\n"
        "/glossary <term> - look up a medical abbreviation or a typical adult "
        "lab reference range. Run /glossary with no term to see what's covered.\n\n"
        "/recent - re-open one of your last few /dose lookups.\n\n"
        "/bookmarks - drugs you've saved with the 🔖 button after a /dose lookup "
        "(remove one with /unbookmark <name>).\n\n"
        "/feedback - report a problem or give feedback; goes straight to the admin "
        "(same as the 🐞 Report a problem / Give Feedback button in the menu below).\n\n"
        "/support - get help directly from the admin (same as the 🆘 Support button in the menu below).\n\n"
        "/terms - terms of service.\n\n"
        "💊 Drugs Info (menu button) - the drug interaction checker, and Drug LookUp for asking "
        "anything about a drug, answered from its FDA label.\n\n"
        "🧮 Calculators (menu button) - the clinical calculators.\n\n"
        "🧠 Study Tools (menu button) - flashcards, the PDF splitter (splits an "
        "uploaded PDF into one file per chapter without saving it or offering to index it -- sending "
        "a PDF directly to the chat still does the full save+index flow), notes, Ask My Books, and "
        "bookmarks."
    )


@dp.message(ButtonText(BTN_MY_PLAN))
async def btn_my_plan(message: Message):
    await customer_flow._show_plan(message.answer, accounts.data_uid(message.from_user.id))


@dp.message(ButtonText(BTN_LANGUAGE))
async def btn_language(message: Message):
    await customer_flow._prompt_language(message.answer)


@dp.message(ButtonText(BTN_DRUGS_INFO))
async def btn_drugs_info(message: Message):
    lang = subscriptions.get_language(accounts.data_uid(message.from_user.id))
    title = ui_text.t(lang, "💊 Drugs Info")
    await message.answer(
        f"*{title}*\n\n{ui_text.t(lang, 'Pick one:')}",
        parse_mode="Markdown",
        reply_markup=drugs_info_kb(lang),
    )


@dp.message(ButtonText(BTN_CALCULATORS))
async def btn_calculators(message: Message):
    """
    Straight to the calculators, with no submenu in between: they were one
    tap down inside "Clinical Tools" and are now a top-level button, so a
    second menu here would just put back the tap that removing it saved.
    """
    await cmd_calculators(message)


@dp.message(ButtonText(BTN_STUDY_TOOLS))
async def btn_study_tools(message: Message):
    lang = subscriptions.get_language(accounts.data_uid(message.from_user.id))
    title = ui_text.t(lang, "🧠 Study Tools")
    await message.answer(
        f"*{title}*\n\n{ui_text.t(lang, 'Pick one:')}",
        parse_mode="Markdown",
        reply_markup=study_tools_kb(lang),
    )


@dp.message(ButtonText(BTN_ADMIN))
async def btn_admin(message: Message, state: FSMContext):
    await admin_flow.cmd_admin(message, state)


@dp.message(ButtonText(BTN_FEEDBACK))
async def btn_feedback(message: Message, state: FSMContext):
    await customer_flow._prompt_feedback(message.answer, state)


@dp.message(ButtonText(BTN_SUPPORT))
async def btn_support(message: Message, state: FSMContext):
    """
    A real, direct Telegram chat with the admin -- not one relayed through
    this bot -- when config.SUPPORT_ADMIN_USERNAME is set: a URL button
    (https://t.me/<username>) is the officially reliable way to deep-link
    into a chat regardless of whether that admin and this user have ever
    interacted before. Falls back to the same live-forward prompt Report a
    problem uses (customer_flow.py's _prompt_support) when no username is
    configured, since there's nothing to link to.
    """
    if SUPPORT_ADMIN_USERNAME:
        await message.answer(
            "🆘 Tap below to open a direct chat with the admin.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="💬 Chat with the admin", url=f"https://t.me/{SUPPORT_ADMIN_USERNAME}")]]
            ),
        )
    else:
        await customer_flow._prompt_support(message.answer, state)


@dp.message(Command("cancel"), SplitStates.awaiting_pdf)
async def cancel_pdf_split(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Cancelled.")


@dp.callback_query(F.data.in_({"study:ecg", "study:lab"}) | F.data.startswith("lab:mode:"))
async def handle_retired_ecg_lab(callback: CallbackQuery):
    """
    ECG and lab interpretation were retired. Their buttons are gone from
    every menu, but inline keyboards already delivered stay tappable in a
    user's chat history forever -- this answers those taps instead of
    leaving Telegram's loading spinner hanging on a callback nobody handles.
    """
    await callback.answer(
        "ECG and lab interpretation have been retired. Try 📚 Book Shelf, 💊 Drugs Info or 🧮 Calculators.",
        show_alert=True,
    )


@dp.callback_query(F.data == "clin:calc")
async def handle_clin_calc(callback: CallbackQuery):
    await callback.answer()
    await cmd_calculators(callback.message)


@dp.callback_query(F.data == "clin:interactions")
async def handle_clin_interactions(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await cmd_interactions(callback.message, state)


@dp.callback_query(F.data == "clin:dose")
async def handle_clin_dose(callback: CallbackQuery):
    await callback.answer()
    bot_info = await bot.get_me()
    await callback.message.answer(
        "Tap the button below, then start typing a drug name — "
        "you'll see live suggestions to pick from.",
        reply_markup=drug_search_inline_kb(bot_info.username),
    )


@dp.callback_query(F.data == "study:pdfsplit")
async def handle_study_pdfsplit(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await state.set_state(SplitStates.awaiting_pdf)
    await callback.message.answer(
        "✂️ Send the PDF you want split into chapters. I'll send the chapters straight back as "
        "separate files -- nothing is saved to your library or offered for 💬 Ask My Books/📚 Book Shelf.",
        reply_markup=cancel_kb(),
    )


@dp.callback_query(F.data == "study:askbooks")
async def handle_study_askbooks(callback: CallbackQuery):
    await callback.answer()
    await show_book_picker(callback.message.answer, accounts.data_uid(callback.from_user.id))


@dp.callback_query(F.data == "study:bookmarks")
async def handle_study_bookmarks(callback: CallbackQuery):
    await callback.answer()
    await _send_bookmarks(callback.message.answer, accounts.data_uid(callback.from_user.id))


@dp.inline_query()
async def handle_inline_drug_search(inline_query: InlineQuery):
    prefix = inline_query.query.strip()

    if len(prefix) < 2:
        await inline_query.answer([], cache_time=1, is_personal=True)
        return

    try:
        names = await search_drug_names(prefix)
    except Exception:
        logger.exception("Inline drug search failed")
        names = []

    results = [
        InlineQueryResultArticle(
            id=str(i),
            title=name,
            description="Tap to look up dosing & label info",
            input_message_content=InputTextMessageContent(message_text=f"/dose {name}"),
        )
        for i, name in enumerate(names)
    ]

    await inline_query.answer(results, cache_time=30, is_personal=True)


async def _safe_edit(status_msg, text: str) -> None:
    """
    Edit a status message, or send the text new if that fails. Used once the
    work is done: a deleted status message (or a 429 on the edit) used to
    raise there and throw away a finished split -- chapters unsent, book
    unregistered, allowance kept.
    """
    try:
        await status_msg.edit_text(text)
    except TelegramAPIError:
        try:
            await status_msg.answer(text)
        except TelegramAPIError:
            logger.warning("Couldn't show status: %s", text[:80])


async def _dose_lookup_and_show(answer_fn, drug_name: str, user_id: int | None) -> None:
    """
    Shared core of /dose: look up a drug and show the section-picker menu.
    Factored out so /recent and /bookmarks 'tap to look up again' buttons
    (and /dose itself) all go through the same lookup/error-handling/history
    logic instead of three copies drifting apart over time.
    answer_fn is message.answer or callback.message.answer.
    """
    if drug_lookup.name_too_long(drug_name):
        await answer_fn(drug_lookup.TOO_LONG_MESSAGE)
        return
    status_msg = await answer_fn(f"Looking up {drug_name}...")

    try:
        sections = await asyncio.wait_for(lookup_drug(drug_name), timeout=25)
    except asyncio.TimeoutError:
        await status_msg.edit_text(
            "The FDA database took too long to respond. Please try again in a moment."
        )
        return
    except DrugLookupRateLimitedError as e:
        await status_msg.edit_text(str(e))
        return
    except DrugNotFoundError:
        # Not necessarily a wrong name: it may be misspelled, a brand the FDA
        # record doesn't carry, or written in the user's own language (the
        # openFDA index is English-only). Ask what was meant and offer it
        # back rather than dead-ending. See name_resolver.py.
        await _offer_drug_suggestions(status_msg, drug_name)
        return
    except Exception as e:
        logger.exception("Drug lookup failed")
        await status_msg.edit_text("The lookup failed. Please try again in a moment.")
        return

    await _show_dose_menu(status_msg.edit_text, sections, drug_name, user_id)


async def _show_dose_menu(edit_fn, sections: dict, drug_name: str, user_id: int | None) -> None:
    """The section-picker menu for an already-fetched label -- shared by a direct hit and a confirmed suggestion."""
    sections_present = available_sections(sections)
    cache_id = session_cache.put(sections)
    name = sections.get("_name", drug_name)

    if user_id is not None:
        try:
            await user_history.record_recent(user_id, name)
        except Exception:
            # Recording history is a nice-to-have -- a disk/IO hiccup here
            # should never take down the lookup the user actually asked for.
            logger.exception("Failed to record recent lookup for user %s", user_id)

    menu_text = f"💊 *{md_bold(name)}* — found {len(sections_present)} section(s). Tap what you need:"
    try:
        await edit_fn(
            menu_text, parse_mode="Markdown", reply_markup=drug_sections_kb(cache_id, sections_present)
        )
    except TelegramBadRequest:
        await edit_fn(
            menu_text.replace("*", ""), reply_markup=drug_sections_kb(cache_id, sections_present)
        )


async def _verify_drug_candidate(name: str):
    """Look a suggested name up; None if it doesn't actually resolve."""
    try:
        sections = await asyncio.wait_for(lookup_drug(name), timeout=25)
    except Exception:
        return None
    return sections.get("_name", name), sections


async def _offer_drug_suggestions(status_msg, raw_name: str) -> None:
    """
    Ask what the user meant and offer the candidates that really resolve.

    Every candidate is verified against openFDA before being shown -- Claude
    naming a real drug is no guarantee a label exists under that name, and a
    button that fails when tapped is worse than no button. Verified
    concurrently, so N candidates cost one round-trip rather than N.
    """
    await status_msg.edit_text(f"No FDA label found for '{raw_name}'. Checking what you might have meant...")

    try:
        candidates = await asyncio.wait_for(
            asyncio.to_thread(name_resolver.resolve_drug_names, raw_name), timeout=20
        )
    except Exception:
        logger.exception("name_resolver.resolve_drug_names failed for '%s'", raw_name)
        candidates = []

    options = []
    seen = set()
    for item in await asyncio.gather(*(_verify_drug_candidate(c) for c in candidates)):
        if item is None:
            continue
        display_name, sections = item
        if display_name.lower() in seen:
            continue
        seen.add(display_name.lower())
        options.append((session_cache.put(sections), display_name))

    if not options:
        await status_msg.edit_text(
            f"No FDA label found for '{raw_name}', and I couldn't work out what you meant.\n\n"
            "Try the plain generic name (e.g. 'amoxicillin' rather than 'Amoxil 500mg')."
        )
        return

    # Plain text: names come from openFDA and can carry characters Telegram's
    # legacy Markdown treats as formatting, which would make it reject the
    # edit and leave the user on "Checking..." with no buttons at all.
    prompt = (
        f"Did you mean {options[0][1]}?"
        if len(options) == 1
        else f"I couldn't find '{raw_name}'. Did you mean one of these?"
    )
    await status_msg.edit_text(prompt, reply_markup=drug_suggestion_kb(options, "dose:pick"))


@dp.callback_query(F.data == "ui:cancel")
async def handle_ui_cancel(callback: CallbackQuery, state: FSMContext):
    """
    The ❌ Cancel button on any "send me something" prompt.

    Registered on `dp` rather than in any one flow so it works whichever
    flow's state is active -- aiogram checks the dispatcher's own handlers
    before descending into sub-routers, so a single handler here clears
    the state no matter which module set it.
    """
    await callback.answer()
    await state.clear()
    await callback.message.answer("Cancelled.")


@dp.callback_query(F.data == "dose:pick:none")
async def handle_dose_suggestion_rejected(callback: CallbackQuery):
    await callback.answer()
    await callback.message.answer("Okay -- try /dose again with a different spelling, or the generic name.")


@dp.callback_query(F.data.startswith("dose:pick:"))
async def handle_dose_suggestion_picked(callback: CallbackQuery):
    cache_id = callback.data.split(":", 2)[2]
    sections = session_cache.get(cache_id)
    if sections is None:
        await callback.answer("That suggestion expired. Please run /dose again.", show_alert=True)
        return
    await callback.answer()
    sent = await callback.message.answer("Loading...")
    await _show_dose_menu(sent.edit_text, sections, sections.get("_name", "this drug"), accounts.data_uid(callback.from_user.id))


@dp.message(Command("dose"))
async def cmd_dose(message: Message):
    args = message.text.split(maxsplit=1)
    if len(args) < 2:
        await message.answer(
            "Usage: /dose <drug name>\nExample: /dose sertraline"
        )
        return

    await _dose_lookup_and_show(message.answer, args[1].strip(), user_id=accounts.data_uid(message.from_user.id))


@dp.callback_query(F.data.startswith("bm:add:"))
async def handle_bookmark_add(callback: CallbackQuery):
    cache_id = callback.data.split(":", 2)[2]
    sections = session_cache.get(cache_id)
    if sections is None:
        await callback.answer("This lookup expired. Please run /dose again.", show_alert=True)
        return

    name = sections.get("_name", "this drug")
    try:
        result = await user_history.add_bookmark(accounts.data_uid(callback.from_user.id), name)
    except Exception:
        logger.exception("Failed to add bookmark for user %s", accounts.data_uid(callback.from_user.id))
        await callback.answer("Couldn't save that bookmark right now.", show_alert=True)
        return

    if result == "added":
        await callback.answer(f"🔖 Bookmarked {name}.")
    elif result == "duplicate":
        await callback.answer(f"{name} is already bookmarked.")
    else:
        await callback.answer(
            f"Bookmark list is full ({user_history.MAX_BOOKMARKS}) -- remove one with /unbookmark first.",
            show_alert=True,
        )


@dp.callback_query(F.data.startswith("pdfexp:"))
async def handle_pdf_export(callback: CallbackQuery):
    cache_id = callback.data.split(":", 1)[1]
    sections = session_cache.get(cache_id)
    if sections is None:
        await callback.answer("This lookup expired. Please run /dose again.", show_alert=True)
        return

    await callback.answer("Generating PDF...")
    name = sections.get("_name", "drug")

    try:
        text, _table_entries = format_drug_info(sections)
        # PDF generation is CPU-bound (reportlab layout) -- run off the event
        # loop so it can't stall other users' updates while it renders.
        pdf_bytes = await asyncio.to_thread(
            pdf_export.generate_text_pdf, f"{name} — FDA Label Reference", text
        )
    except Exception:
        logger.exception("PDF export failed for %s", name)
        await callback.message.answer("Couldn't generate the PDF export right now.")
        return

    filename = (re.sub(r"[^\w.-]", "_", name).strip("._") or "drug")[:50] + ".pdf"
    try:
        await callback.message.answer_document(
            BufferedInputFile(pdf_bytes, filename=filename),
            caption=f"{name} — FDA label reference (exported). Note: any tables in the label are not "
                    "included here -- see the section buttons above for those as images.",
        )
    except TelegramAPIError:
        logger.exception("Failed to send exported PDF for %s", name)
        await callback.message.answer("Generated the PDF but couldn't send it (Telegram rejected the file).")


@dp.message(Command("recent"))
async def cmd_recent(message: Message):
    names = await user_history.get_recent(accounts.data_uid(message.from_user.id))
    if not names:
        await message.answer("No recent lookups yet -- try /dose <drug name> first.")
        return
    await message.answer(
        "🕘 *Recent lookups* — tap to look up again:",
        parse_mode="Markdown",
        reply_markup=recent_list_kb(names, "recent"),
    )


async def _send_bookmarks(answer_fn, user_id: int) -> None:
    names = await user_history.get_bookmarks(user_id)
    if not names:
        await answer_fn(
            "No bookmarks yet -- after a /dose lookup, tap '🔖 Bookmark this drug' to save it here."
        )
        return
    await answer_fn(
        "🔖 *Bookmarked drugs* — tap to look up again (or /unbookmark <name> to remove one):",
        parse_mode="Markdown",
        reply_markup=recent_list_kb(names, "bookmark"),
    )


@dp.message(Command("bookmarks"))
async def cmd_bookmarks(message: Message):
    await _send_bookmarks(message.answer, accounts.data_uid(message.from_user.id))


@dp.message(Command("unbookmark"))
async def cmd_unbookmark(message: Message):
    args = message.text.split(maxsplit=1)
    if len(args) < 2:
        await message.answer("Usage: /unbookmark <drug name> (must match a name shown in /bookmarks)")
        return

    removed = await user_history.remove_bookmark(accounts.data_uid(message.from_user.id), args[1].strip())
    if removed:
        await message.answer(f"Removed {args[1].strip()} from your bookmarks.")
    else:
        await message.answer("That name wasn't found in your bookmarks -- check /bookmarks for the exact name.")


@dp.callback_query(F.data.startswith("redo:"))
async def handle_redo_lookup(callback: CallbackQuery):
    parts = callback.data.split(":", 2)
    if len(parts) != 3:
        await callback.answer("Something went wrong with that button.", show_alert=True)
        return
    _, source, idx_str = parts

    try:
        idx = int(idx_str)
    except ValueError:
        await callback.answer("Something went wrong with that button.", show_alert=True)
        return

    names = await (
        user_history.get_recent(accounts.data_uid(callback.from_user.id))
        if source == "recent"
        else user_history.get_bookmarks(accounts.data_uid(callback.from_user.id))
    )
    if idx < 0 or idx >= len(names):
        await callback.answer(
            "That entry isn't in the list anymore (it may have changed since this menu was shown).",
            show_alert=True,
        )
        return

    await callback.answer()
    await _dose_lookup_and_show(callback.message.answer, names[idx], user_id=accounts.data_uid(callback.from_user.id))


@dp.message(Command("glossary"))
async def cmd_glossary(message: Message):
    args = message.text.split(maxsplit=1)
    if len(args) < 2:
        terms = glossary.all_terms()
        preview = ", ".join(terms[:20]) + (", ..." if len(terms) > 20 else "")
        await message.answer(
            "📖 *Glossary*\n\n"
            "Usage: /glossary <term or abbreviation>\n"
            "Example: /glossary eGFR\n\n"
            f"{len(terms)} terms available, including: {preview}\n\n"
            "_Lab reference ranges shown are typical adult ranges -- always check the reporting "
            "lab's own reference interval, since assay/units/population shift the exact cutoffs._",
            parse_mode="Markdown",
        )
        return

    term = args[1].strip()
    try:
        t, c, d = glossary.lookup_term(term)
    except glossary.GlossaryNotFoundError as e:
        # Prefix/substring matching first (free, instant). Only if that finds
        # nothing does Claude get asked -- which is what makes a term typed
        # in the user's own script resolve, since the glossary itself is
        # English-only. It can only pick from the real term list, and the
        # definition shown is still the curated one.
        matches = glossary.search_glossary(term, limit=8)
        if len(term) > 80:
            await message.answer(str(e))
            return
        if matches:
            await message.answer(str(e) + f"\n\nDid you mean: {', '.join(matches)}?")
            return
        try:
            resolved = await asyncio.wait_for(
                asyncio.to_thread(name_resolver.resolve_glossary_term, term, glossary.all_terms()),
                timeout=20,
            )
        except Exception:
            logger.exception("name_resolver.resolve_glossary_term failed for '%s'", term)
            resolved = None
        if resolved is None:
            await message.answer(str(e))
            return
        t, c, d = glossary.lookup_term(resolved)
        await message.answer(
            f"Showing *{md_bold(t)}* -- the closest glossary entry to \"{md(term)}\".",
            parse_mode="Markdown",
        )

    await message.answer(glossary.format_entry(t, c, d), parse_mode="Markdown")


@dp.message(Command("pregnancy"))
async def cmd_pregnancy(message: Message):
    args = message.text.split(maxsplit=1)
    if len(args) < 2:
        await message.answer("Usage: /pregnancy <drug name>\nExample: /pregnancy sertraline")
        return

    drug_name = args[1].strip()
    if drug_lookup.name_too_long(drug_name):
        await message.answer(drug_lookup.TOO_LONG_MESSAGE)
        return
    status_msg = await message.answer(f"Looking up {drug_name}...")

    try:
        sections = await asyncio.wait_for(lookup_drug(drug_name), timeout=25)
    except asyncio.TimeoutError:
        await status_msg.edit_text("The FDA database took too long to respond. Please try again in a moment.")
        return
    except DrugLookupRateLimitedError as e:
        await status_msg.edit_text(str(e))
        return
    except DrugNotFoundError:
        # Same "what did you mean?" fallback as /dose. Its buttons land on
        # the full section menu, where Pregnancy is one more tap -- better
        # than dead-ending a name that was only mistyped or in another script.
        await _offer_drug_suggestions(status_msg, drug_name)
        return
    except Exception as e:
        logger.exception("Drug lookup failed (pregnancy shortcut)")
        await status_msg.edit_text("The lookup failed. Please try again in a moment.")
        return

    await status_msg.edit_text(f"Found {sections.get('_name', drug_name)}.")

    try:
        reply, table_entries = format_pregnancy_lactation(sections)
    except Exception:
        logger.exception("Failed to format pregnancy/lactation view")
        await message.answer("Couldn't display that due to an internal error. Please try /dose instead.")
        return

    with ui_text.untranslated():  # verbatim FDA label text -- not ours to machine-translate
        ok = await send_long_text(message.answer, reply)
    if not ok:
        await message.answer("Couldn't send that (Telegram rejected the message).")
    if table_entries:
        await send_table_entries(message, sections.get("_name", drug_name), table_entries)


@dp.callback_query(F.data.startswith("sec:"))
async def handle_section_tap(callback: CallbackQuery):
    try:
        _, cache_id, concept = callback.data.split(":", 2)
    except ValueError:
        await callback.answer("Something went wrong with that button.", show_alert=True)
        return

    sections = session_cache.get(cache_id)
    if sections is None:
        await callback.answer(
            "This lookup expired. Please run /dose again.", show_alert=True
        )
        return

    # Acknowledge the tap FIRST, before any formatting/sending. If those
    # steps throw for any reason, the spinner still clears and we still
    # have a chance to tell the user something went wrong below, instead
    # of the button just doing nothing with an exception logged server-side
    # and never surfaced.
    await callback.answer()

    try:
        if concept == "_all":
            reply, table_entries = format_drug_info(sections)
        else:
            reply, table_entries = format_section(sections, concept)
    except Exception:
        logger.exception("Failed to format section '%s' for cache_id=%s", concept, cache_id)
        await callback.message.answer(
            "Couldn't display that section due to an internal error. Please try /dose again."
        )
        return

    with ui_text.untranslated():  # verbatim FDA label text -- not ours to machine-translate
        ok = await send_long_text(callback.message.answer, reply)
    if not ok:
        await callback.message.answer(
            "Couldn't send that section (Telegram rejected the message). "
            "Try again, or use /dose again if the problem continues."
        )

    if table_entries:
        drug_name = sections.get("_name", "Drug")
        await send_table_entries(callback.message, drug_name, table_entries)


@dp.message(F.document, admin_flow.AdminStates.awaiting_shared_pdf)
async def handle_shared_pdf_document(message: Message, state: FSMContext):
    """
    An admin adding a book to a specialty library by sending it in chat
    (admin panel -> 🏥 Specialty libraries -> pick one; see admin_flow).
    Registered on `dp`, ahead of the general upload handler, for the same
    reason as handle_book_delivery_document below: otherwise the PDF would
    land on the admin's own shelf instead.

    The state is kept afterwards, so several PDFs can be sent in a row;
    each is indexed in the background and reported when ready.
    """
    uid = message.from_user.id
    if not subscriptions.is_admin(uid):
        await state.clear()
        return
    specialty = (await state.get_data()).get("specialty")
    existing = next((s for s in shared_library.list_specialties() if specialty and s.lower() == specialty.lower()), None)
    if not existing:
        await state.clear()
        await message.answer("That specialty no longer exists. Open /admin -> 🏥 Specialty libraries again.")
        return

    doc = message.document
    file_name = doc.file_name or "book.pdf"
    if doc.mime_type != "application/pdf" and not file_name.lower().endswith(".pdf"):
        await message.answer("That doesn't look like a PDF. Send a .pdf file, or /done to finish.")
        return
    if doc.file_size and doc.file_size > MAX_UPLOAD_BYTES:
        await message.answer(
            f"That file is {doc.file_size / 1024 / 1024:.1f}MB -- over Telegram's "
            f"{MAX_UPLOAD_BYTES // 1024 // 1024}MB limit for files sent to a bot. Upload it from the mini "
            "app's 💬 Ask your books tab instead (🛠 Manage specialty libraries -> Upload a PDF)."
        )
        return

    title = " ".join((message.caption or os.path.splitext(file_name)[0].replace("_", " ")).split())[:200] or "Untitled book"
    book_id = shared_library.new_book_id()
    os.makedirs(shared_library.BOOKS_DIR, exist_ok=True)
    dest = os.path.join(shared_library.BOOKS_DIR, f"{book_id}.pdf")
    status = await message.answer(f"📥 {title}: downloading...")
    try:
        file = await bot.get_file(doc.file_id)
        await bot.download_file(file.file_path, destination=dest)
        page_count = await asyncio.to_thread(open_check, dest)
    except ChapterDetectionError as e:
        _remove_quietly(dest)
        await status.edit_text(f"❌ {title}: {e}")
        return
    except Exception:
        logger.exception("Shared-library chat upload failed for %r", file_name)
        _remove_quietly(dest)
        await status.edit_text(f"❌ {title}: couldn't download that file from Telegram. Please send it again.")
        return

    shared_library.add_book(existing, title, dest, page_count, added_by=uid, book_id=book_id)
    book_store.upload_async(dest)  # the lasting copy, in the bucket
    webapp_api._start_shared_index(book_id)
    await status.edit_text(f"📚 {title} ({page_count} pages) added to {existing}. Making it searchable...")
    asyncio.create_task(_report_shared_index(status, book_id, title, existing, page_count))


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


async def _report_shared_index(status_msg, book_id: str, title: str, specialty: str, page_count: int) -> None:
    """Follow a shared book's index job and keep its chat message up to date until it finishes."""
    deadline = time.monotonic() + scaled_timeout(QA_INDEXING_TIMEOUT_SECONDS, page_count) + 120
    last = None
    while time.monotonic() < deadline:
        await asyncio.sleep(4)
        job = webapp_api.get_job(book_id, "index") or {}
        if job.get("status") == "done":
            book = shared_library.get_book(book_id) or {}
            text = (
                f"✅ {title} is ready in {specialty} ({book.get('num_chunks', 0)} passages). "
                "Everyone on a plan can now tick it in the 💬 Ask your books tab."
            )
        elif job.get("status") == "error":
            text = f"❌ {title}: indexing failed ({job.get('error')}). Retry from the mini app's 💬 Ask your books tab."
        else:
            text = f"📚 {title} ({page_count} pages) added to {specialty}. {job.get('progress') or 'Making it searchable...'}"
        if text != last:
            try:
                await status_msg.edit_text(text)
            except TelegramAPIError:
                pass  # edited too often or message gone -- the next update tries again
            last = text
        if job.get("status") in ("done", "error"):
            return


@dp.message(F.document, admin_flow.AdminStates.awaiting_book_delivery)
async def handle_book_delivery_document(message: Message, state: FSMContext):
    """
    The 📚 Request a Book flow's delivery step -- an admin ran
    /deliverbook <request_id> (admin_flow.py, sets this exact state) and
    this is their next message. Deliberately registered directly on `dp`
    (not admin_flow.py's own router) and BEFORE the unconditional
    @dp.message(F.document) handler below: aiogram checks a Router's own
    handlers before descending into any included sub-router (confirmed
    against aiogram's Router._propagate_event source), so a handler on
    admin_flow.router would never even be reached here -- the plain
    @dp.message(F.document) upload handler below has no state filter at
    all, so it would swallow the admin's delivery PDF first and add it to
    the ADMIN's own library instead of the customer's. See handle_pdf_upload
    below for the general-purpose version of this same download+register
    step; this one is deliberately a simpler, stripped-down copy (no chapter
    detection, no "make searchable" offer) since delivering an already-
    known PDF to someone else's shelf doesn't need either.
    """
    data = await state.get_data()
    request_id = data.get("book_request_id")
    await state.clear()
    if not request_id:
        await message.answer("This session expired. Run /deliverbook <request_id> again.")
        return

    record = book_requests.get_request(request_id)
    if record is None or record["status"] not in ("quoted", "paid"):
        await message.answer("This request is no longer awaiting delivery.")
        return

    doc = message.document
    file_name = doc.file_name or f"{request_id}.pdf"
    if doc.mime_type != "application/pdf" and not file_name.lower().endswith(".pdf"):
        await message.answer("That doesn't look like a PDF. Please send a .pdf file, or /deliverbook again to retry.")
        return
    if doc.file_size and doc.file_size > MAX_UPLOAD_BYTES:
        await message.answer(
            f"That file is {doc.file_size / 1024 / 1024:.1f}MB, over Telegram's "
            f"{MAX_UPLOAD_BYTES // 1024 // 1024}MB bot-download limit. Please send a smaller file."
        )
        return

    # The shelf the book goes on (the customer's data id: their account's,
    # when they are logged in to one) and the Telegram chat it is sent to.
    shelf_id = accounts.data_uid(record.get("data_id") or record["user_id"])
    customer_id = accounts.chat_id_for(record["user_id"])
    library_dir = os.path.join(user_dir(shelf_id), "library")
    os.makedirs(library_dir, exist_ok=True)
    dest_path = unique_path(os.path.join(library_dir, safe_pdf_filename(file_name)))

    status = await message.answer("Downloading and delivering...")
    try:
        file = await bot.get_file(doc.file_id)
        await bot.download_file(file.file_path, destination=dest_path, timeout=120)
    except Exception as e:
        logger.exception("Failed to download book-delivery PDF for request %s", request_id)
        try:
            os.remove(dest_path)  # a partial file must not be left in the customer's library folder
        except OSError:
            pass
        await status.edit_text(f"Couldn't download that file from Telegram ({type(e).__name__}). Please send it again.")
        return

    try:
        page_count = count_pages(dest_path)
    except Exception:
        logger.exception("count_pages failed for delivered book, request %s", request_id)
        page_count = 0

    book_title = os.path.splitext(file_name)[0].strip() or "Requested book"
    library.add_book(shelf_id, book_title, dest_path, page_count, source="request")
    book_store.upload_async(dest_path)  # the lasting copy, in the bucket
    book_requests.set_delivered(request_id)

    try:
        if customer_id is None:
            raise TelegramAPIError(method=None, message="the customer has no Telegram chat")
        with open(dest_path, "rb") as f:
            pdf_bytes = f.read()
        await bot.send_document(
            chat_id=customer_id,
            document=BufferedInputFile(pdf_bytes, filename=safe_pdf_filename(file_name)),
            caption=f"📚 Your requested book is here! It's also on your 📚 Book Shelf now.\n\n{book_title}",
        )
    except TelegramAPIError:
        logger.exception("Failed to send delivered book to customer %s", customer_id)
        await status.edit_text(
            f"Added to user {record['user_id']}'s Book Shelf, but couldn't send them the file directly "
            "(they may have blocked the bot)."
        )
        return

    await status.edit_text(f"✅ Delivered to user {record['user_id']} -- added to their Book Shelf and sent as a file.")


def _pdf_failure_text(pdf_path: str) -> str:
    """
    What to tell a user when processing failed unexpectedly. The raw
    exception used to be shown ("Something went wrong: <traceback text>"),
    which helped nobody; the details are in the log and in 🪵 Recent errors.
    """
    return (
        "Something went wrong reading this PDF. Nothing was used from your allowance -- please try "
        "again in a minute. If it keeps failing, tap 🐞 Report a problem."
    )


@dp.message(F.document, SplitStates.awaiting_pdf)
@subscriptions.ai_action
async def handle_pdf_split_only(message: Message, state: FSMContext):
    """
    The ✂️ PDF Splitter button's document handler -- registered (and so
    matched) before the general handle_pdf_upload below, since aiogram
    tries handlers on the same router in registration order and this one's
    SplitStates.awaiting_pdf filter only matches right after btn_pdf_split
    set that state. Deliberately a stripped-down copy of handle_pdf_upload's
    download/split steps rather than a shared helper with a "should I save"
    flag: it skips the library.add_book/set_chapters registration, the
    "make searchable" offer, and the chapter-AI (Summarize/Quiz) buttons on
    each sent chapter entirely -- a plain split-and-send, nothing kept on
    the server past this request and nothing surfaced on 📚 Book Shelf or
    💬 Ask My Books.
    """
    await state.clear()
    doc = message.document
    file_name = doc.file_name or ""

    if doc.mime_type != "application/pdf" and not file_name.lower().endswith(".pdf"):
        await message.answer("That doesn't look like a PDF. Please send a .pdf file.")
        return

    if doc.file_size and doc.file_size > MAX_UPLOAD_BYTES:
        await message.answer(
            f"That file is {doc.file_size / 1024 / 1024:.1f}MB, which is over "
            f"Telegram's {MAX_UPLOAD_BYTES // 1024 // 1024}MB limit for files sent to a bot in chat. "
            f"Open 📚 Book Shelf and tap + to upload it there instead -- that takes books up to "
            f"{MAX_SHELF_UPLOAD_BYTES // 1024 // 1024}MB."
        )
        return

    status_msg = await message.answer("Got it. Downloading...")

    # One private folder per upload: two PDFs sent together used to share
    # "chapters_split_only", so one upload's cleanup deleted the other's
    # chapter files mid-send.
    workdir = tempfile.mkdtemp(prefix="split-", dir=user_dir(accounts.data_uid(message.from_user.id)))
    local_pdf_path = os.path.join(workdir, safe_pdf_filename(file_name))
    output_dir = os.path.join(workdir, "chapters")

    try:
        subscriptions.consume(accounts.data_uid(message.from_user.id), "books")
    except subscriptions.QuotaExceeded as e:
        shutil.rmtree(workdir, ignore_errors=True)
        await status_msg.edit_text(str(e))
        return
    succeeded = False

    try:
        file = await bot.get_file(doc.file_id)
        await bot.download_file(file.file_path, destination=local_pdf_path, timeout=120)
    except Exception:
        logger.exception("Failed to download uploaded PDF for split-only")
        subscriptions.refund(accounts.data_uid(message.from_user.id), "books")
        shutil.rmtree(workdir, ignore_errors=True)
        await status_msg.edit_text("Couldn't download that file from Telegram. Please send it again.")
        return

    await status_msg.edit_text("Downloaded. Reading pages and detecting chapters with AI...")

    loop = asyncio.get_running_loop()

    def progress_cb(done: int, total_pages: int) -> None:
        async def _edit():
            try:
                await status_msg.edit_text(
                    "Downloaded. Reading pages and detecting chapters with AI... "
                    f"({done}/{total_pages} pages read)"
                )
            except TelegramBadRequest:
                pass  # unchanged text, or edited too soon after the last edit -- harmless
            except Exception:
                logger.exception("Failed to post PDF-splitting progress update")

        asyncio.run_coroutine_threadsafe(_edit(), loop)

    budget = PDF_PROCESSING_TIMEOUT_SECONDS
    try:
        try:
            # The time budget grows with the book: a 3,000-page text needs
            # several times what a 300-page one does, and a fixed cap cut
            # long books off mid-read.
            budget = scaled_timeout(
                PDF_PROCESSING_TIMEOUT_SECONDS, await asyncio.to_thread(open_check, local_pdf_path)
            )
            chapters, output_paths = await asyncio.wait_for(
                asyncio.to_thread(process_pdf, local_pdf_path, output_dir, progress_cb),
                timeout=budget,
            )
        except asyncio.TimeoutError:
            await status_msg.edit_text(
                "This PDF is taking too long to process (over "
                f"{budget // 60} minutes) -- it's likely "
                "very long or has complex, image/table-heavy pages. Try a "
                "shorter book, or split it into smaller files yourself first."
            )
            return
        except ChapterDetectionError as e:
            await status_msg.edit_text(f"Couldn't split this PDF: {e}")
            return
        except Exception:
            logger.exception("Unexpected error splitting PDF (split-only)")
            await status_msg.edit_text(_pdf_failure_text(local_pdf_path))
            return

        succeeded = True
        await _safe_edit(status_msg, f"Found {len(chapters)} chapter(s). Sending them now...")

        sent, total = await send_documents_safely(message, chapters, output_paths)

        if sent < total:
            await message.answer(
                f"Sent {sent} of {total} chapter(s) -- the rest failed to send "
                "(they may be too large for Telegram). Check the logs, or try again."
            )
        else:
            await message.answer("Done. Tap ✂️ PDF Splitter again anytime.")
    finally:
        if not succeeded:
            subscriptions.refund(accounts.data_uid(message.from_user.id), "books")
        shutil.rmtree(workdir, ignore_errors=True)


@dp.message(F.document, F.chat.type == "private", F.caption.regexp(r"^/restore(@\w+)?\s*$"))
async def handle_restore_file(message: Message):
    """A backup file sent with /restore as its caption (admin_flow.cmd_restore). On dp itself, before the upload handler below swallows every document."""
    await admin_flow.cmd_restore(message)


@dp.message(F.document)
@subscriptions.ai_action
async def handle_pdf_upload(message: Message):
    """
    Download a PDF, split it into chapters with AI, register it in the
    shared book registry (library.py) -- which immediately makes it show up
    on the 📚 Book Shelf mini app too -- and offer to index it for "Ask my
    book" Q&A.

    The original PDF is MOVED (never deleted) into a per-user library/
    subfolder after chapters are sent, and is kept indefinitely from then
    on: unlike the earlier version of this feature, an upload is no longer
    a one-shot "split, maybe index, then forget it" flow -- once a book is
    on the shelf, its Divide-into-chapters/Read/Summarize/Quiz/Ask actions
    can all be used again later from the mini app, and all of them need the
    real file, not just a cached extract. This matters immediately, too:
    indexing itself is triggered by a button tap that happens AFTER this
    handler returns, so if the `finally` block below deleted the source PDF
    the way earlier versions did, there would be nothing left to index by
    the time that tap arrives.
    """
    doc = message.document
    file_name = doc.file_name or ""

    if doc.mime_type != "application/pdf" and not file_name.lower().endswith(".pdf"):
        await message.answer("That doesn't look like a PDF. Please send a .pdf file.")
        return

    # Telegram's Bot API cannot download files over 20MB at all -- check
    # this up front so a large textbook fails with a clear message instead
    # of getting stuck on "Downloading..." forever with no explanation.
    if doc.file_size and doc.file_size > MAX_UPLOAD_BYTES:
        await message.answer(
            f"That file is {doc.file_size / 1024 / 1024:.1f}MB, which is over "
            f"Telegram's {MAX_UPLOAD_BYTES // 1024 // 1024}MB limit for files sent to a bot in chat. "
            f"Open 📚 Book Shelf and tap + to upload it there instead -- that takes books up to "
            f"{MAX_SHELF_UPLOAD_BYTES // 1024 // 1024}MB."
        )
        return

    # Free-plan shelf cap, checked BEFORE the download and the (expensive,
    # AI-backed) chapter split rather than at the library.add_book() call
    # further down -- otherwise a free user with a full shelf would sit
    # through the entire upload and processing run only to be told at the
    # very end that the book can't be kept.
    #
    # The slot is RESERVED for the whole run (shelf_slot), not just checked:
    # a bare check let five PDFs sent together all pass a 2-book limit,
    # since none of them was on the shelf yet when the others looked.
    uid = accounts.data_uid(message.from_user.id)
    try:
        slot = subscriptions.shelf_slot(uid, library.count_toward_shelf_limit(uid))
        slot.__enter__()
    except subscriptions.ShelfLimitReached as e:
        await message.answer(str(e))
        return
    try:
        subscriptions.consume(uid, "books")
    except subscriptions.QuotaExceeded as e:
        slot.__exit__(None, None, None)
        await message.answer(str(e))
        return

    try:
        await _process_chat_upload(message, doc, file_name)
    finally:
        slot.__exit__(None, None, None)


async def _process_chat_upload(message: Message, doc, file_name: str) -> None:
    """The body of handle_pdf_upload, run while it holds a shelf slot and a "books" unit."""
    uid = accounts.data_uid(message.from_user.id)
    status_msg = await message.answer("Got it. Downloading...")
    succeeded = False

    library_dir = os.path.join(user_dir(uid), "library")
    # One private folder per upload: every chat upload used to share
    # STORAGE_DIR/<uid>/chapters, so two PDFs sent together deleted each
    # other's chapter files mid-send, and a same-named pair overwrote each
    # other's download.
    workdir = tempfile.mkdtemp(prefix="upload-", dir=user_dir(uid))

    # Sanitize the filename Telegram gives us -- it's client-supplied and,
    # sent via the raw Bot API, could contain path-traversal sequences
    # (e.g. "../../evil.pdf") that would otherwise let a download land
    # outside this user's storage folder.
    local_pdf_path = os.path.join(workdir, safe_pdf_filename(file_name))
    output_dir = os.path.join(workdir, "chapters")

    try:
        file = await bot.get_file(doc.file_id)
        await bot.download_file(file.file_path, destination=local_pdf_path, timeout=120)
    except Exception:
        logger.exception("Failed to download uploaded PDF")
        subscriptions.refund(uid, "books")
        shutil.rmtree(workdir, ignore_errors=True)
        await status_msg.edit_text("Couldn't download that file from Telegram. Please send it again.")
        return

    # Medical books only (book_check.py). Admins' own uploads aren't checked.
    if not subscriptions.is_admin(uid):
        await status_msg.edit_text("Downloaded. Checking the book...")
        book_title = os.path.splitext(file_name)[0].strip() or "Untitled book"
        # Already in the specialty library? Then it isn't added (everyone on a plan can read
        # that copy; for the others it is locked, so they may add their own).
        library_open = await asyncio.to_thread(subscriptions.library_access, uid)
        dup = library_open and await asyncio.to_thread(book_dupes.find, [book_title, file_name], local_pdf_path)
        if not dup:
            try:
                subscriptions.require_credits(uid)   # the check is an AI call: only while credits are left
            except subscriptions.QuotaExceeded as e:
                subscriptions.refund(uid, "books")
                shutil.rmtree(workdir, ignore_errors=True)
                await status_msg.edit_text(str(e))
                return
        verdict = None if dup else await asyncio.to_thread(book_check.check, local_pdf_path, file_name, book_title)
        if library_open and verdict and verdict.get("book_title"):
            dup = await asyncio.to_thread(book_dupes.find, [verdict["book_title"]])
        if dup:
            subscriptions.refund(uid, "books")
            shutil.rmtree(workdir, ignore_errors=True)
            await status_msg.edit_text(
                "📚 " + book_dupes.message(dup) + "\n\nOpen the app (📚 Book Shelf → Specialty books) to read it."
            )
            return
        if verdict["medical"] is False:
            try:
                record = await asyncio.to_thread(
                    book_check.set_aside, uid, local_pdf_path, source="chat",
                    filename=safe_pdf_filename(file_name), title=book_title, verdict=verdict,
                )
                markup = appeal_flow.appeal_button(record["id"])
                text = appeal_flow.refusal_text(record)
            except Exception:
                logger.exception("Couldn't set a refused chat upload aside")
                markup = None
                text = "🚫 Only medical books are allowed in Medical Toolkit, so this file wasn't added."
            subscriptions.refund(uid, "books")
            shutil.rmtree(workdir, ignore_errors=True)
            await status_msg.edit_text(text, reply_markup=markup)
            return

    await status_msg.edit_text("Downloaded. Reading pages and detecting chapters with AI...")

    # process_pdf() runs pdfplumber extraction + Claude chapter-detection in
    # a worker thread (asyncio.to_thread). A plain SYNCHRONOUS progress_cb is
    # passed straight into that thread, so it must not touch the event loop
    # directly -- it hands the actual message edit back to the loop via
    # run_coroutine_threadsafe. Without this, a big or image/table-heavy PDF
    # would sit on "Reading pages and detecting chapters..." with zero
    # feedback for however long extraction takes, indistinguishable from a
    # genuine hang.
    loop = asyncio.get_running_loop()

    def progress_cb(done: int, total_pages: int) -> None:
        async def _edit():
            try:
                await status_msg.edit_text(
                    "Downloaded. Reading pages and detecting chapters with AI... "
                    f"({done}/{total_pages} pages read)"
                )
            except TelegramBadRequest:
                pass  # unchanged text, or edited too soon after the last edit -- harmless
            except Exception:
                logger.exception("Failed to post PDF-processing progress update")

        asyncio.run_coroutine_threadsafe(_edit(), loop)

    budget = PDF_PROCESSING_TIMEOUT_SECONDS
    try:
        try:
            # The time budget grows with the book: a 3,000-page text needs
            # several times what a 300-page one does, and a fixed cap cut
            # long books off mid-read.
            budget = scaled_timeout(
                PDF_PROCESSING_TIMEOUT_SECONDS, await asyncio.to_thread(open_check, local_pdf_path)
            )
            chapters, output_paths = await asyncio.wait_for(
                asyncio.to_thread(process_pdf, local_pdf_path, output_dir, progress_cb),
                timeout=budget,
            )
        except asyncio.TimeoutError:
            # Note: this makes the bot GIVE UP waiting -- it can't force-kill
            # the worker thread underneath (Python threads aren't
            # cancellable), so the extraction may keep running in the
            # background briefly. That's a fixed cost of using a thread pool
            # for a blocking library; the important part is the user isn't
            # left staring at a frozen status message with no way out.
            await status_msg.edit_text(
                "This PDF is taking too long to process (over "
                f"{budget // 60} minutes) -- it's likely "
                "very long or has complex, image/table-heavy pages. Try a "
                "shorter book, or split it into smaller files yourself first."
            )
            return
        except ChapterDetectionError as e:
            await status_msg.edit_text(f"Couldn't split this PDF: {e}")
            return
        except Exception:
            logger.exception("Unexpected error processing PDF")
            await status_msg.edit_text(_pdf_failure_text(local_pdf_path))
            return

        succeeded = True
        await _safe_edit(status_msg, f"Found {len(chapters)} chapter(s). Sending them now...")

        sent, total = await send_documents_safely(
            message, chapters, output_paths, get_reply_markup=build_chapter_ai_kb
        )

        if sent < total:
            await message.answer(
                f"Sent {sent} of {total} chapter(s) -- the rest failed to send "
                "(they may be too large for Telegram). Check the logs, or try "
                "re-uploading the PDF."
            )

        # Move (never delete) the original PDF into this user's durable
        # library folder so it survives this handler's own cleanup below --
        # see the function docstring for why a plain delete here would break
        # the later "Make searchable" indexing step. Then register it in the
        # shared book registry (library.py) -- the same registry the Book
        # Shelf mini app reads -- with the chapters we just detected already
        # attached, so a chat-uploaded book shows up there fully divided,
        # with no need to divide it again from the mini app.
        ask_kb = None
        try:
            os.makedirs(library_dir, exist_ok=True)
            library_pdf_path = unique_path(os.path.join(library_dir, safe_pdf_filename(file_name)))
            shutil.move(local_pdf_path, library_pdf_path)
            book_title = os.path.splitext(file_name)[0].strip() or "Untitled book"

            try:
                page_count = await asyncio.to_thread(count_pages, library_pdf_path)
            except Exception:
                # process_pdf just read this exact file successfully, so this
                # should essentially never happen -- fall back to the number
                # of chapters detected rather than failing the whole upload
                # over a page-count re-check.
                logger.exception("count_pages failed on a file process_pdf just read: %s", library_pdf_path)
                page_count = len(chapters)

            book_id = library.add_book(uid, book_title, library_pdf_path, page_count, source="chat")
            book_store.upload_async(library_pdf_path)  # the lasting copy, in the bucket
            library.set_chapters(uid, book_id, compute_chapter_ranges(chapters, page_count))

            pending_id = session_cache.put({"book_id": book_id})
            ask_kb = make_searchable_kb(pending_id)
        except Exception:
            # Broad on purpose: a failure here (move, registry write, page
            # re-count) should never take down the whole upload -- the user
            # has already received their chapters either way, so just skip
            # the "make searchable"/Book Shelf registration this once rather
            # than losing the "Sent N chapter(s)" confirmation below too.
            logger.exception("Failed to register uploaded PDF into the library -- Q&A indexing won't be offered")

        if ask_kb is not None:
            await message.answer(
                "Want to ask this book questions directly, in plain language? "
                "Tap below and I'll index the whole thing (can take a little "
                "while for a long book).",
                reply_markup=ask_kb,
            )
        else:
            await message.answer("Done. Send another PDF anytime.")
    finally:
        # The source PDF has either been moved into the library folder above
        # (so this is a no-op) or, if that move never happened -- processing
        # failed/timed out, or the move itself failed -- it's still sitting
        # at local_pdf_path and gets cleaned up here so a stream of failed
        # uploads can't fill the disk. Split chapter files have already been
        # delivered to the user (or failed permanently) either way.
        if not succeeded:
            subscriptions.refund(uid, "books")
        shutil.rmtree(workdir, ignore_errors=True)


_REMINDER_CHECK_INTERVAL_SECONDS = 3600  # checked hourly; should_send_reminder_today enforces "at most once/day"


async def _daily_flashcard_reminder_loop():
    """
    Background task, run alongside polling/the webapp server (see main()'s
    asyncio.gather below), that nudges each user -- at most once per UTC
    calendar day -- about flashcards due for spaced-repetition review.

    Checked hourly rather than at one fixed time of day: what actually
    enforces "at most once per day" is flashcards.should_send_reminder_today,
    so a restart/redeploy mid-day can never cause a duplicate reminder, and a
    user's first-ever due cards still get flagged within an hour rather than
    waiting for some fixed clock time that may not suit every user's timezone.
    """
    while True:
        try:
            for user_id in subscriptions.all_user_ids():
                try:
                    # The cards are kept under the data id; the reminder goes
                    # to the Telegram chat logged in to that account, if any.
                    if accounts.data_uid(user_id) != user_id:
                        continue  # a logged-in Telegram id: reminded through its account's entry
                    chat_id = accounts.chat_id_for(user_id)
                    if chat_id is None:
                        continue  # an account used only on the website
                    if not flashcards.should_send_reminder_today(user_id):
                        continue
                    books = library.usable_books(user_id)
                    if not books:
                        continue
                    due = flashcards.count_due_all_books(user_id, list(books.keys()))
                    if due <= 0:
                        continue
                    await bot.send_message(
                        chat_id=chat_id,
                        text=f"🗂 You have {due} flashcard(s) due for review today. "
                        "Tap 🧠 Study Tools -> 🗂 Flashcards to review them.",
                    )
                    flashcards.mark_reminder_sent(user_id)
                except TelegramAPIError:
                    logger.warning("Flashcard reminder failed for user %s (likely blocked the bot)", user_id)
                except Exception:
                    logger.exception("Flashcard reminder check failed for user %s", user_id)
                await asyncio.sleep(0.05)  # keep this loop from hammering Telegram's rate limits
        except Exception:
            logger.exception("Flashcard reminder loop iteration failed -- will retry next interval")
        await asyncio.sleep(_REMINDER_CHECK_INTERVAL_SECONDS)


async def _return_free_memory_loop():
    """
    Hands memory freed after a big job (reading a 4,000-page book can take
    10 GB) back to the system. Without this the C allocator keeps it, and
    Railway bills the process at its peak size until the next restart.
    """
    import ctypes
    import gc
    try:
        libc = ctypes.CDLL("libc.so.6")
    except OSError:
        return
    while True:
        await asyncio.sleep(120)
        try:
            gc.collect()
            await asyncio.to_thread(libc.malloc_trim, 0)
        except Exception:
            return


async def main():
    """
    Runs the chat bot's polling loop and the Book Shelf mini app's web
    server side by side, in the SAME process and event loop. This is
    deliberate, not just convenient: both need access to the same
    STORAGE_DIR filesystem (uploaded PDFs, library.py's registry, pdf_qa's
    indexes), and running them as two separate processes/dynos on most
    hosting platforms would mean two separate, non-shared filesystems --
    the mini app would upload a book the bot could never see, or vice
    versa. One process, one event loop, one disk sidesteps that entirely.

    If dp.start_polling(bot) or server.serve() raises, asyncio.gather lets
    the exception propagate and this process exits non-zero -- the hosting
    platform's own restart policy (e.g. Heroku's) is what should bring it
    back up, not a retry loop in here.
    """
    os.makedirs(STORAGE_DIR, exist_ok=True)
    # One account, one set of data: before anything is served, merge what
    # accounts still have under their Telegram ids into their data ids
    # (once per account; see data_migration).
    try:
        import data_migration
        await asyncio.to_thread(data_migration.run_startup)
    except Exception:
        logger.exception("Shared-data migration failed (the bot starts anyway; it is tried again at the next start)")
        try:
            admin_log.record_error(sys.exc_info()[1], "Shared-data migration failed")
        except Exception:
            pass
    book_store.start_background_sync()  # books into the Railway bucket; the volume becomes a cache
    if not WEBAPP_URL:
        logger.warning(
            "WEBAPP_URL is not set -- the 📚 Book Shelf button will be hidden from the main menu, "
            "but its web server still runs at /webapp/ if you want to test it directly."
        )
        try:
            await bot.set_chat_menu_button(menu_button=MenuButtonDefault())
        except TelegramAPIError:
            logger.exception("Failed to reset the chat menu button to default.")
    else:
        # This is the PRIMARY, confirmed-working way users open the Book
        # Shelf: Telegram's own persistent "Menu" button, next to the
        # message box, in every private chat with this bot. Setting it here
        # (rather than requiring the bot owner to configure it by hand via
        # @BotFather's /setmenubutton) means it's always in sync with
        # whatever WEBAPP_URL is currently deployed, and it's set with no
        # chat_id so it applies as the default for every user at once.
        try:
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(text="📚 Book Shelf", web_app=WebAppInfo(url=WEBAPP_URL))
            )
        except TelegramAPIError:
            logger.exception("Failed to set the chat menu button to the Book Shelf web app.")
    asyncio.create_task(_sync_bot_profile())
    # Top up the translation cache for every language already in use, in
    # the background. A deploy that adds or reworks a message would
    # otherwise leave it untranslated until some user happened to be the
    # first to trigger it and waited for it. Languages with nothing
    # missing cost nothing, so this is usually a no-op.
    asyncio.create_task(asyncio.to_thread(ui_text.warm_known_languages))
    # One line per external service in the log ("KEY CHECK OK/FAIL ..."),
    # so a bad key or empty balance shows up at deploy time, not as a
    # user's failed request.
    asyncio.create_task(health_check.log_startup_checks())

    async def _log_plan_costs():
        # What each plan's customers really cost (last 30 days), for reading from the service logs.
        try:
            report = await asyncio.to_thread(subscriptions.plan_cost_report, 30)
            logger.warning("PLAN COSTS %s", json.dumps(report))
        except Exception:
            logger.exception("Plan cost report failed")

    asyncio.create_task(_log_plan_costs())
    asyncio.create_task(_return_free_memory_loop())
    import promos
    asyncio.create_task(promos.watch_loop(bot))   # 🎁 the trial's reminder and the free days' end message
    asyncio.create_task(panel_link.refresh_loop())   # the admin panel's lock switch (idle without PANEL_TOOLKIT_KEY)
    asyncio.create_task(panel_link.inbox_loop())     # 📥 its messages to the admins, to the panel's Inbox (idle without the key)
    install_panel_lock_on_dp()
    import backups
    asyncio.create_task(backups.daily_loop(bot))  # encrypted state backups to the bucket (and weekly to the admin)
    # Specialty books uploaded before chapter division became automatic.
    asyncio.create_task(webapp_api.backfill_shared_chapters())
    book_dupes.start_backfill()  # file hashes of specialty books, to recognise customers' copies

    server_config = uvicorn.Config(webapp_app, host="0.0.0.0", port=PORT, log_level="info")
    server = uvicorn.Server(server_config)
    await asyncio.gather(
        dp.start_polling(bot),
        server.serve(),
        _daily_flashcard_reminder_loop(),
    )


if __name__ == "__main__":
    asyncio.run(main())
