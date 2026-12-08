"""
Admin panel -- opens only for Telegram user ids listed in config.ADMIN_USER_IDS.
Every handler in this module re-checks subscriptions.is_admin() itself (not
just at the menu-open step) so a stale/forwarded callback_data from an old
message can never be replayed by a non-admin to reach an admin action.

Covers: bot-wide stats, subscription lookup/grant/revoke, a running API cost
dashboard, broadcast, block/unblock, a "test functionality" smoke-test menu,
recent server-side errors, user-submitted 🐞 problem reports, and the admin
side of 📚 Request a Book (/pricebook, /deliverbook -- see book_requests.py
for the full pending -> quoted -> paid -> delivered flow) -- see
keyboards.py's admin_menu_kb() for the top-level menu these all hang off of.
"""

import asyncio
import math
import logging
import os
import time

from aiogram import Router, F
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

import accounts
import admin_log
import book_requests
import chapter_ai
import cost_ledger
import subscriptions
from keyboards import (
    admin_menu_kb,
    admin_lookup_result_kb,
    admin_test_menu_kb,
    admin_specialties_kb,
    specialty_key,
    book_request_offer_kb,
)

logger = logging.getLogger(__name__)

router = Router(name="admin_flow")
# The admin panel only answers in a private chat: in a group its replies
# (user lookups, reports) would be posted for everyone there.
router.message.filter(F.chat.type == "private")
router.callback_query.filter(F.message.chat.type == "private")

_TEST_CHAPTER_TEXT = (
    "Chapter 1: The Cardiac Cycle\n\n"
    "The cardiac cycle consists of systole (ventricular contraction and ejection) and diastole "
    "(ventricular relaxation and filling). Normal resting heart rate is 60-100 beats per minute. "
    "The cycle is divided into isovolumetric contraction, ejection, isovolumetric relaxation, and "
    "filling phases, each corresponding to specific heart sounds and pressure-volume changes."
)


class AdminStates(StatesGroup):
    awaiting_lookup = State()
    awaiting_broadcast = State()
    awaiting_custom_days = State()
    awaiting_book_delivery = State()
    awaiting_specialty_name = State()
    awaiting_shared_pdf = State()   # data: specialty -- PDFs sent now go into that specialty


async def _require_admin_message(message: Message) -> bool:
    if not subscriptions.is_admin(message.from_user.id):
        await message.answer("This isn't available to you.")
        return False
    return True


async def _require_admin_callback(callback: CallbackQuery) -> bool:
    if not subscriptions.is_admin(callback.from_user.id):
        await callback.answer("This isn't available to you.", show_alert=True)
        return False
    return True


@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext):
    if not await _require_admin_message(message):
        return
    await state.clear()
    await message.answer("🛠 *Admin Panel*", parse_mode="Markdown", reply_markup=admin_menu_kb())


@router.callback_query(F.data == "open_admin_panel")
async def open_admin_panel(callback: CallbackQuery, state: FSMContext):
    """The '⚙️ Admin panel' button under /start (the bot has no fixed keyboard any more)."""
    if not subscriptions.is_admin(callback.from_user.id):
        await callback.answer("Admins only.", show_alert=True)
        return
    await state.clear()
    await callback.answer()
    await callback.message.answer("🛠 *Admin Panel*", parse_mode="Markdown", reply_markup=admin_menu_kb())


def _stats_since_text() -> str:
    import datetime as _dt
    return _dt.datetime.fromtimestamp(subscriptions.stats_start(), _dt.timezone.utc).strftime("%d %b %Y %H:%M UTC")


@router.callback_query(F.data == "admin:stats")
async def handle_stats(callback: CallbackQuery):
    if not await _require_admin_callback(callback):
        return
    await callback.answer()
    stats = subscriptions.get_bot_stats()
    total = stats["total_users"]

    text = (
        "📊 *Bot-wide stats*\n"
        f"_Since {_stats_since_text()}_\n\n"
        f"Users (new since then): {total}\n"
        f"Premium users: {stats['premium_users']}\n"
        f"Active (7d): {stats['active_7d']}\n"
        f"Active (30d): {stats['active_30d']}"
    )
    await callback.message.answer(text, parse_mode="Markdown")


@router.callback_query(F.data == "admin:cost")
async def handle_cost(callback: CallbackQuery):
    if not await _require_admin_callback(callback):
        return
    await callback.answer()
    summary = cost_ledger.summarize_costs(days=30, since=subscriptions.stats_start())
    # Deliberately PLAIN text, no parse_mode -- feature names below are
    # internal code identifiers (e.g. "interaction_name_resolve",
    # "ecg_interpretation_verify") containing underscores, which Telegram's
    # legacy Markdown parser treats as italic markers. Concatenated into one
    # message, the total underscore count across every feature line can
    # land on odd (Telegram pairs them up sequentially across the WHOLE
    # text, not per line), which makes Telegram reject the message outright
    # with "can't parse entities" -- silently, since that error is caught
    # by bot.py's global_error_handler rather than shown here. This was
    # confirmed as the actual cause of "Cost dashboard doesn't work": it
    # only broke once enough multi-underscore feature names existed to tip
    # the parity, so it looked fine for a long time before it didn't.
    lines = ["💰 API cost dashboard (last 30 days, counted from " + _stats_since_text() + ")", "", f"Total: ${summary['total_usd']:.2f} across {summary['calls']} call(s)", ""]
    if summary["by_feature"]:
        lines.append("By feature:")
        for feature, usd in sorted(summary["by_feature"].items(), key=lambda kv: -kv[1]):
            lines.append(f"  {feature}: ${usd:.2f}")
    else:
        lines.append("No cost data logged yet.")
    await callback.message.answer("\n".join(lines))


@router.callback_query(F.data == "admin:errors")
async def handle_errors(callback: CallbackQuery):
    if not await _require_admin_callback(callback):
        return
    await callback.answer()
    errors = admin_log.recent_errors(10)
    if not errors:
        await callback.message.answer("🪵 No errors recorded recently.")
        return
    # Plain text -- e['error'] is raw exception text (often containing
    # underscores from Python identifiers), which breaks Telegram's legacy
    # Markdown parser the same way the cost dashboard broke; see handle_cost.
    lines = ["🪵 Recent errors (most recent first)", ""]
    for e in errors:
        when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(e["ts"]))
        lines.append(f"{when} [{e.get('context', '?')}] {e['error']}")
    await callback.message.answer("\n".join(lines)[:4000])


@router.callback_query(F.data == "admin:reports")
async def handle_reports(callback: CallbackQuery):
    if not await _require_admin_callback(callback):
        return
    await callback.answer()
    reports = admin_log.recent_reports(10)
    if not reports:
        await callback.message.answer("🐞 No problems reported recently.")
        return
    # Plain text -- r['text'] is arbitrary user-typed free text; see handle_cost.
    lines = ["🐞 Reported problems (most recent first)", ""]
    for r in reports:
        when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(r["ts"]))
        lines.append(f"{when} {r['who']} (id {r['user_id']}):\n{r['text']}\n")
    await callback.message.answer("\n".join(lines)[:4000])


@router.callback_query(F.data == "admin:bookrequests")
async def handle_book_requests(callback: CallbackQuery):
    if not await _require_admin_callback(callback):
        return
    await callback.answer()
    pending = book_requests.list_pending()
    if not pending:
        await callback.message.answer("📚 No pending book requests right now.")
        return
    # Plain text -- r['url']/r['note'] are arbitrary free text, and URLs
    # very commonly contain underscores; see handle_cost.
    lines = ["📚 Pending book requests (oldest first)", ""]
    for r in pending:
        when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(r["created_at"]))
        note_line = f"\n  Note: {r['note']}" if r.get("note") else ""
        lines.append(
            f"{when} {r['who']}\n  {r['url']}{note_line}\n"
            f"  Quote: /pricebook {r['request_id']} <price in USD>"
        )
    await callback.message.answer("\n\n".join(lines)[:4000])


@router.callback_query(F.data == "admin:subs")
async def handle_subs_prompt(callback: CallbackQuery, state: FSMContext):
    if not await _require_admin_callback(callback):
        return
    await callback.answer()
    await state.set_state(AdminStates.awaiting_lookup)
    await callback.message.answer("Send the Telegram user id, or @username, to look up.")


@router.message(AdminStates.awaiting_lookup, ~(F.text.startswith("/")))
async def handle_lookup_input(message: Message, state: FSMContext):
    if not await _require_admin_message(message):
        await state.clear()
        return
    await state.clear()

    raw = (message.text or "").strip()
    target_id = None
    if raw.startswith("@"):
        target_id = subscriptions.find_user_id_by_username(raw)
        if target_id is None:
            await message.answer(f"No known user with username {raw}. They need to have used the bot at least once.")
            return
    else:
        try:
            target_id = int(raw)
        except ValueError:
            await message.answer("Send a numeric Telegram user id, or an @username.")
            return

    await _send_lookup_result(message.answer, target_id)


async def _send_lookup_result(answer_fn, target_id: int):
    # Plain text -- premium_source can be a free-form string like
    # "bookreq_<id>" containing underscores; see handle_cost.
    sub = subscriptions.get_status(target_id)
    tier = subscriptions.tier_of(target_id)
    lines = [f"👤 User {target_id}", "", f"Plan: {subscriptions.tier_label(tier)}"]
    if sub.get("plan") == "premium" and sub.get("premium_until"):
        until = time.strftime("%Y-%m-%d", time.gmtime(sub["premium_until"]))
        lines.append(f"Premium days until: {until} (source: {sub.get('premium_source')}, "
                     f"plan {subscriptions.tier_label(subscriptions.clean_tier(sub.get('premium_tier')))})")
    credits = subscriptions.credit_status(target_id)
    if credits and not credits.get("unlimited"):
        lines.extend(subscriptions.credit_bar_text(credits))
    lines.append(f"Usage today: {sub['usage']}; this week: {sub.get('week_usage')}; this month: {sub['month_usage']}")
    lines.append(f"Blocked: {'yes' if sub.get('blocked') else 'no'}")
    await answer_fn("\n".join(lines), reply_markup=admin_lookup_result_kb(target_id, sub.get("blocked", False)))


@router.callback_query(F.data.startswith("admin:grant:"))
async def handle_grant(callback: CallbackQuery):
    if not await _require_admin_callback(callback):
        return
    _, _, target_id_str, days_str = callback.data.split(":", 3)
    target_id, days = int(target_id_str), int(days_str)
    subscriptions.grant_premium(target_id, days=days, source="admin")
    await callback.answer(f"Granted {days} day(s) of Premium.")
    await _send_lookup_result(callback.message.answer, target_id)


@router.callback_query(F.data.startswith("admin:tier:"))
async def handle_set_tier(callback: CallbackQuery):
    """Which plan this Telegram account's Premium days are on (Premium days are granted with the buttons below)."""
    if not await _require_admin_callback(callback):
        return
    _, _, target_id_str, tier = callback.data.split(":", 3)
    try:
        subscriptions.set_premium_tier(int(target_id_str), tier)
    except ValueError:
        await callback.answer("Unknown plan.")
        return
    await callback.answer(f"Plan set to {subscriptions.tier_label(tier)}.")
    await _send_lookup_result(callback.message.answer, int(target_id_str))


@router.callback_query(F.data.startswith("admin:credits:"))
async def handle_add_credits(callback: CallbackQuery):
    """Add an extra credit pack (sold in the sales bot) to this Telegram account's own Premium."""
    if not await _require_admin_callback(callback):
        return
    _, _, target_id_str, amount = callback.data.split(":", 3)
    target_id = int(target_id_str)
    if subscriptions.tier_of(target_id) in (None, "admin"):
        await callback.answer("They have no plan to add credits to.", show_alert=True)
        return
    subscriptions.add_extra_credits(int(amount), user_id=target_id)
    await callback.answer(f"Added {amount} credits.")
    await _send_lookup_result(callback.message.answer, target_id)


@router.callback_query(F.data.startswith("admin:grantcustom:"))
async def handle_grant_custom_prompt(callback: CallbackQuery, state: FSMContext):
    if not await _require_admin_callback(callback):
        return
    target_id = int(callback.data.split(":", 2)[2])
    await callback.answer()
    await state.set_state(AdminStates.awaiting_custom_days)
    await state.update_data(grant_target_id=target_id)
    await callback.message.answer(
        f"Send the number of days of Premium to grant user {target_id} (whole number, e.g. 45). /cancel to abort."
    )


@router.message(Command("cancel"), AdminStates.awaiting_custom_days)
async def handle_grant_custom_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Cancelled.")


@router.message(AdminStates.awaiting_custom_days, ~(F.text.startswith("/")))
async def handle_grant_custom_days(message: Message, state: FSMContext):
    if not await _require_admin_message(message):
        await state.clear()
        return

    data = await state.get_data()
    target_id = data.get("grant_target_id")
    if target_id is None:
        await state.clear()
        await message.answer("This session expired. Open 💳 Subscriptions and try again.")
        return

    try:
        days = int((message.text or "").strip())
        # Capped: a huge number overflowed the date shown in My Plan and the
        # admin lookup for that user.
        if days <= 0 or days > 36500:
            raise ValueError
    except ValueError:
        await message.answer("Please send a whole number of days from 1 to 36500 (e.g. 45), or /cancel to abort.")
        return

    await state.clear()
    subscriptions.grant_premium(target_id, days=days, source="admin")
    await message.answer(f"Granted {days} day(s) of Premium.")
    await _send_lookup_result(message.answer, target_id)


@router.callback_query(F.data.startswith("admin:revoke:"))
async def handle_revoke(callback: CallbackQuery):
    if not await _require_admin_callback(callback):
        return
    target_id = int(callback.data.split(":", 2)[2])
    subscriptions.revoke_premium(target_id)
    await callback.answer("Premium revoked.")
    await _send_lookup_result(callback.message.answer, target_id)


@router.callback_query(F.data.startswith("admin:block:"))
async def handle_block_toggle(callback: CallbackQuery):
    if not await _require_admin_callback(callback):
        return
    _, _, target_id_str, action = callback.data.split(":", 3)
    target_id = int(target_id_str)
    subscriptions.set_blocked(target_id, blocked=(action == "on"))
    await callback.answer("Blocked." if action == "on" else "Unblocked.")
    await _send_lookup_result(callback.message.answer, target_id)


@router.callback_query(F.data == "admin:broadcast")
async def handle_broadcast_prompt(callback: CallbackQuery, state: FSMContext):
    if not await _require_admin_callback(callback):
        return
    await callback.answer()
    await state.set_state(AdminStates.awaiting_broadcast)
    await callback.message.answer("Send the message to broadcast to every user. /cancel to abort.")


@router.message(Command("cancel"), AdminStates.awaiting_broadcast)
async def handle_broadcast_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Broadcast cancelled.")


# Commands are left alone (so a /replyuser typed while this is pending goes
# to its own handler, not to every user), and nothing is sent before the
# admin has seen a preview and tapped Send.
@router.message(AdminStates.awaiting_broadcast, ~(F.text.startswith("/")))
async def handle_broadcast_text(message: Message, state: FSMContext):
    if not await _require_admin_message(message):
        await state.clear()
        return
    text = message.text or ""
    if not text.strip():
        await message.answer("Send the broadcast as a text message, or /cancel.")
        return
    await state.update_data(broadcast_text=text)
    count = len(subscriptions.all_user_ids())
    await message.answer(
        f"Preview -- this goes to {count} user(s):\n\n📢 {text}",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text=f"📢 Send to {count}", callback_data="admin:bcast:go"),
            InlineKeyboardButton(text="✖️ Cancel", callback_data="admin:bcast:no"),
        ]]),
    )


@router.callback_query(F.data.in_({"admin:bcast:go", "admin:bcast:no"}))
async def handle_broadcast_confirm(callback: CallbackQuery, state: FSMContext):
    if not await _require_admin_callback(callback):
        return
    data = await state.get_data()
    text = data.get("broadcast_text") if await state.get_state() == AdminStates.awaiting_broadcast.state else None
    await state.clear()
    await callback.answer()
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except TelegramAPIError:
        pass
    if callback.data == "admin:bcast:no" or not text:
        await callback.message.answer("Broadcast cancelled." if callback.data == "admin:bcast:no" else "Nothing to send -- start again from 📢 Broadcast.")
        return
    await _send_broadcast(callback.message, text)


async def _send_broadcast(message: Message, text: str) -> None:
    from bot_instance import bot as tg_bot  # local import: avoids a circular import with bot.py at module load time

    # Telegram chats only: an account's data id is in the index too, and is not a chat.
    ids = [uid for uid in subscriptions.all_user_ids() if not accounts.is_data_id(uid)]
    sent = 0
    for uid in ids:
        try:
            await tg_bot.send_message(chat_id=uid, text=f"📢 {text}")
            sent += 1
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 0.5)
            try:
                await tg_bot.send_message(chat_id=uid, text=f"📢 {text}")
                sent += 1
            except TelegramAPIError:
                logger.warning("Broadcast failed for user %s after retry", uid)
        except TelegramAPIError:
            logger.warning("Broadcast failed for user %s (likely blocked the bot)", uid)
        await asyncio.sleep(0.05)

    await message.answer(f"Broadcast sent to {sent}/{len(ids)} user(s).")


@router.callback_query(F.data == "admin:test")
async def handle_test_menu(callback: CallbackQuery):
    if not await _require_admin_callback(callback):
        return
    await callback.answer()
    await callback.message.answer("🧪 Tap a feature to fire a live test call against it.", reply_markup=admin_test_menu_kb())


@router.callback_query(F.data.startswith("admin:testrun:"))
async def handle_test_run(callback: CallbackQuery):
    if not await _require_admin_callback(callback):
        return
    feature = callback.data.split(":", 2)[2]
    await callback.answer("Running...")
    start = time.monotonic()
    try:
        if feature == "summary":
            result = await asyncio.to_thread(chapter_ai.summarize_chapter_full, "Test Chapter", _TEST_CHAPTER_TEXT)
        elif feature == "quiz":
            result = await asyncio.to_thread(chapter_ai.quiz_chapter, "Test Chapter", _TEST_CHAPTER_TEXT, False, 2)
        elif feature == "mnemonics":
            result = await asyncio.to_thread(chapter_ai.generate_mnemonics, "Test Chapter", _TEST_CHAPTER_TEXT)
        elif feature == "keys":
            import health_check

            report = health_check.format_results(await health_check.run_checks())
            await callback.message.answer(f"🔑 API key check ({time.monotonic() - start:.1f}s)\n\n{report}")
            return
        else:
            await callback.message.answer("Unknown test.")
            return
    except Exception as e:
        elapsed = time.monotonic() - start
        await callback.message.answer(f"❌ {feature} test FAILED after {elapsed:.1f}s: {e}")
        return

    elapsed = time.monotonic() - start
    preview = (result or "")[:300]
    await callback.message.answer(f"✅ {feature} test OK in {elapsed:.1f}s.\n\nPreview:\n{preview}")


@router.message(Command("replyuser"))
async def cmd_reply_user(message: Message):
    """
    /replyuser <user_id> <message> -- the admin's reply half of every
    user-initiated contact flow in customer_flow.py: "pay another way"
    (handle_contact_admin_send), "🐞 Report a problem" (handle_feedback_send),
    and "🆘 Support" (handle_support_send). All three forward the user's
    message to every admin and tell them to expect a reply via this exact
    command. Deliberately a plain command rather than an FSM step: an admin
    might field several of these at once, interleaved with other chat
    activity, and a stateful "who am I replying to right now" flow would
    make that awkward.
    """
    if not await _require_admin_message(message):
        return

    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 3:
        await message.answer("Usage: /replyuser <user_id> <message>")
        return

    try:
        target_id = int(parts[1])
    except ValueError:
        await message.answer("The first argument must be a numeric Telegram user id.")
        return

    from bot_instance import bot as tg_bot

    try:
        await tg_bot.send_message(chat_id=target_id, text=f"💬 Message from the admin:\n\n{parts[2]}")
        await message.answer(f"Sent to user {target_id}.")
    except TelegramAPIError:
        logger.exception("Failed to send admin reply to user %s", target_id)
        await message.answer(f"Couldn't reach user {target_id} (they may have blocked the bot).")


# ---------------------------------------------------------------------------
# 🏥 Specialty libraries -- adding books by sending them in chat
# ---------------------------------------------------------------------------
# The mini app's Ask tab can do this too, but sending a PDF straight into
# the chat is quicker for the admin. Telegram caps a bot's downloads at
# 20 MB, so bigger books still go through the mini app's uploader. The
# document itself is received by bot.py's handle_shared_pdf_document (it
# has to be registered on the dispatcher, ahead of the general upload
# handler -- see that function).


async def _show_specialties(answer_fn) -> None:
    import shared_library

    catalog = shared_library.catalog()
    lines = ["🏥 Specialty libraries", ""]
    if catalog:
        for spec in catalog:
            ready = sum(1 for b in spec["books"] if b["qa_indexed"])
            lines.append(f"• {spec['name']}: " + (f"{len(spec['books'])} book(s), {ready} ready" if spec["books"] else "coming soon"))
        lines += ["", "Pick a specialty to add books to it, or create a new one."]
    else:
        lines.append("No specialties yet. Create the first one.")
    await answer_fn("\n".join(lines), reply_markup=admin_specialties_kb(catalog))


@router.callback_query(F.data == "admin:shlib")
async def handle_shared_libraries(callback: CallbackQuery, state: FSMContext):
    if not await _require_admin_callback(callback):
        return
    await callback.answer()
    await state.clear()
    await _show_specialties(callback.message.answer)


@router.callback_query(F.data == "admin:shnew")
async def handle_new_specialty(callback: CallbackQuery, state: FSMContext):
    if not await _require_admin_callback(callback):
        return
    await callback.answer()
    await state.set_state(AdminStates.awaiting_specialty_name)
    await callback.message.answer("Type the new specialty's name (e.g. Psychiatry). /cancel to stop.")


@router.message(Command("cancel"), AdminStates.awaiting_specialty_name)
@router.message(Command("cancel"), AdminStates.awaiting_shared_pdf)
@router.message(Command("done"), AdminStates.awaiting_shared_pdf)
async def handle_shared_done(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Done. Books still indexing will finish on their own; I'll post when each is ready.")


@router.message(AdminStates.awaiting_specialty_name, F.text & ~F.text.startswith("/"))
async def handle_specialty_name(message: Message, state: FSMContext):
    if not await _require_admin_message(message):
        return
    import shared_library

    try:
        name = shared_library.add_specialty(message.text)
    except shared_library.SharedLibraryError as e:
        await message.answer(f"{e} Try again, or /cancel.")
        return
    await _await_shared_pdfs(message.answer, state, name)


@router.callback_query(F.data.startswith("admin:shspec:"))
async def handle_pick_specialty(callback: CallbackQuery, state: FSMContext):
    if not await _require_admin_callback(callback):
        return
    import shared_library

    key = callback.data.split(":", 2)[2]
    name = next((s for s in shared_library.list_specialties() if specialty_key(s) == key), None)
    if name is None:
        await callback.answer("That specialty no longer exists.", show_alert=True)
        return
    await callback.answer()
    await _await_shared_pdfs(callback.message.answer, state, name)


async def _await_shared_pdfs(answer_fn, state: FSMContext, specialty: str) -> None:
    from config import MAX_UPLOAD_BYTES

    await state.set_state(AdminStates.awaiting_shared_pdf)
    await state.update_data(specialty=specialty)
    await answer_fn(
        f"📥 Send PDFs for {specialty} now -- as many as you like, one after another. Each is added "
        "and made searchable for every user automatically; I'll post when each one is ready.\n\n"
        "The file name becomes the book title (add a caption to the file to set a different title).\n"
        f"Chat files are limited to {MAX_UPLOAD_BYTES // 1024 // 1024} MB by Telegram -- use the mini "
        "app's 💬 Ask your books tab for bigger books.\n\n"
        "/done when finished."
    )


@router.message(Command("pricebook"))
async def cmd_price_book(message: Message):
    """
    /pricebook <request_id> <price_usd> -- quotes a customer's 📚 Request a
    Book (book_requests.py) submission. Sends the customer an "✅ Accept"
    button, which sends them to the sales bot to pay; deliver with
    /deliverbook once the payment shows up there.
    """
    if not await _require_admin_message(message):
        return

    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 3:
        await message.answer("Usage: /pricebook <request_id> <price in USD, e.g. 12.50>")
        return

    request_id = parts[1]
    try:
        price_usd = float(parts[2])
        # "nan" and "inf" parse as floats and passed a "<= 0" check.
        if not math.isfinite(price_usd) or price_usd <= 0 or price_usd > 1000:
            raise ValueError
    except ValueError:
        await message.answer("The price must be a number between 0 and 1000 (USD), e.g. 12.50.")
        return

    record = book_requests.get_request(request_id)
    if record is None:
        await message.answer(f"No book request found with id {request_id}.")
        return
    if record["status"] != "pending":
        await message.answer(f"This request is already '{record['status']}', not pending a quote.")
        return

    book_requests.set_quote(request_id, price_usd)

    from bot_instance import bot as tg_bot

    try:
        await tg_bot.send_message(
            chat_id=record["user_id"],
            text=(
                f"📚 Your requested book is available!\n\n{record['url']}\n\n"
                f"Price: ${price_usd:.2f}\n\n"
                "Tap below to accept (you pay in the sales bot), or decline."
            ),
            reply_markup=book_request_offer_kb(request_id, price_usd),
        )
        await message.answer(f"Quote sent to user {record['user_id']}: ${price_usd:.2f}.")
    except TelegramAPIError:
        logger.exception("Failed to send book quote to user %s", record["user_id"])
        await message.answer(f"Couldn't reach user {record['user_id']} (they may have blocked the bot).")


@router.message(Command("deliverbook"))
async def cmd_deliver_book(message: Message, state: FSMContext):
    """
    /deliverbook <request_id> -- starts delivery of a book request: one the
    customer has paid for in the sales bot (status "quoted" -- check the
    payment there first), or an older one already marked "paid".
    The admin's very next message must be the PDF document itself; see
    bot.py's handle_book_delivery_document for what happens once it
    arrives -- that handler lives on the Dispatcher directly (not this
    module's router) so it's checked BEFORE bot.py's own unconditional
    @dp.message(F.document) upload handler, which would otherwise swallow
    the admin's delivery PDF into the ADMIN's own library instead of the
    customer's (see that handler's docstring for the full reasoning).
    """
    if not await _require_admin_message(message):
        return

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.answer("Usage: /deliverbook <request_id> (then send the PDF as your next message)")
        return

    request_id = parts[1].strip()
    record = book_requests.get_request(request_id)
    if record is None:
        await message.answer(f"No book request found with id {request_id}.")
        return
    if record["status"] not in ("quoted", "paid"):
        await message.answer(f"This request is '{record['status']}' -- nothing to deliver.")
        return

    await state.set_state(AdminStates.awaiting_book_delivery)
    await state.update_data(book_request_id=request_id)
    await message.answer(f"Send the PDF for request {request_id} now (user {record['user_id']}). /cancel to abort.")


@router.message(Command("cancel"), AdminStates.awaiting_book_delivery)
async def cmd_cancel_book_delivery(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Delivery cancelled.")


def register_admin_handlers(dp) -> None:
    dp.include_router(router)


_TRIAL_TIMEOUT_SECONDS = 2400  # a hung run must not hold the flag (and its threads) until a restart
_trial_running = False


@router.message(Command("drugqatrial"))
async def cmd_drug_qa_trial(message: Message):
    """
    /drugqatrial -- the same 21 Drug LookUp questions answered by the current
    model and by the other of Sonnet 5 / Haiku 5.5, sent back as a side-by-side HTML report.
    Costs well under $1; takes a few minutes.
    """
    global _trial_running
    if not await _require_admin_message(message):
        return
    if _trial_running or _case_trial_running or _model_trial_running or _bookmark_test_running:
        await message.answer("A trial is already running; the report will arrive when it finishes.")
        return
    import drug_qa_trial
    from aiogram.types import BufferedInputFile

    _trial_running = True
    await message.answer(f"Running 21 Drug LookUp questions through {' and '.join(drug_qa_trial.MODELS)}. "
                         "This takes a few minutes; the report will come here.")

    async def go():
        global _trial_running
        try:
            report, totals = await asyncio.wait_for(drug_qa_trial.run(), timeout=_TRIAL_TIMEOUT_SECONDS)
            summary = "\n".join(f"{m}: ${t['usd']:.3f} for {t['n']} answers, {t['seconds'] / max(t['n'], 1):.1f} s each"
                                for m, t in totals.items())
            await message.answer_document(
                BufferedInputFile(report.encode("utf-8"), filename="drug_lookup_model_trial.html"),
                caption="Drug LookUp model trial\n" + summary,
            )
        except Exception:
            logger.exception("Drug QA trial failed")
            await message.answer("The trial failed; see the server logs.")
        finally:
            _trial_running = False

    asyncio.create_task(go())


_case_trial_running = False


@router.message(Command("casetrial"))
async def cmd_case_trial(message: Message):
    """
    /casetrial -- patient-case feedback for the same answers written by the
    current model and by Claude Haiku 5.5, as a side-by-side HTML report.
    """
    global _case_trial_running
    if not await _require_admin_message(message):
        return
    if _trial_running or _case_trial_running or _model_trial_running or _bookmark_test_running:
        await message.answer("A case trial is already running; the report will arrive when it finishes.")
        return
    import case_trial
    from aiogram.types import BufferedInputFile

    _case_trial_running = True
    await message.answer(f"Grading up to {case_trial.CASES} patient cases with {' and '.join(case_trial.MODELS)}. "
                         "This takes a few minutes; the report will come here.")

    async def go():
        global _case_trial_running
        try:
            report, totals = await asyncio.wait_for(case_trial.run(), timeout=_TRIAL_TIMEOUT_SECONDS)
            summary = "\n".join(f"{m}: ${t['usd']:.3f} for {t['n']} gradings, {t['seconds'] / max(t['n'], 1):.1f} s each"
                                for m, t in totals.items())
            await message.answer_document(
                BufferedInputFile(report.encode("utf-8"), filename="case_feedback_model_trial.html"),
                caption="Case feedback model trial\n" + summary,
            )
        except Exception:
            logger.exception("Case trial failed")
            await message.answer("The case trial failed; see the server logs.")
        finally:
            _case_trial_running = False

    asyncio.create_task(go())


_model_trial_running = False


@router.message(Command("modeltrial"))
async def cmd_model_trial(message: Message):
    """
    /modeltrial -- every feature still on the main model (summaries,
    flashcards, mnemonics, quizzes, case writing, explain, Ask, chapter
    detection, interaction checks, dose review) run on the same real inputs
    by the main model and by Claude Haiku 5.5, as a side-by-side HTML report.
    """
    global _model_trial_running
    if not await _require_admin_message(message):
        return
    if _trial_running or _case_trial_running or _model_trial_running or _bookmark_test_running:
        await message.answer("A model trial is already running; the report will arrive when it finishes.")
        return
    import model_trial
    from aiogram.types import BufferedInputFile

    _model_trial_running = True
    await message.answer(f"Running every main-model feature with {' and '.join(model_trial.MODELS)} on two "
                         "specialty books and four made-up patients. This takes 10-20 minutes and costs about "
                         "$1-3; the report will come here.")

    async def go():
        global _model_trial_running
        try:
            report, totals = await asyncio.wait_for(model_trial.run(), timeout=_TRIAL_TIMEOUT_SECONDS)
            summary = "\n".join(f"{m}: ${t['usd']:.3f} for {t['n']} runs" for m, t in totals.items())
            await message.answer_document(
                BufferedInputFile(report.encode("utf-8"), filename="model_trial.html"),
                caption="Model trial, every feature\n" + summary,
            )
        except Exception:
            logger.exception("Model trial failed")
            await message.answer("The model trial failed; see the server logs.")
        finally:
            _model_trial_running = False

    asyncio.create_task(go())



_bookmark_test_running = False


def _chapter_lines(chapters: list[dict], previews: list[str] | None = None, raw: dict | None = None) -> str:
    """One line per chapter; with previews, the start of that page's text, and "(moved +1)" when the check shifted it."""
    out = []
    for c in chapters:
        p = c["start_page"]
        line = f"p{p} {c['title']}"
        if raw is not None and raw.get(c["title"]) not in (None, p):
            line += f"  (bookmark p{raw[c["title"]]})"
        if previews and 0 < p <= len(previews):
            line += "\n      page: " + " ".join(previews[p - 1].split())[:70]
        out.append(line)
    return "\n".join(out)


@router.message(Command("bookmarktest"))
async def cmd_bookmark_test(message: Message):
    """
    /bookmarktest -- for each specialty-library book: does it have chapter
    bookmarks, what the Haiku-checked list gives, and how it compares with the
    chapters the book has now. Saves nothing.
    """
    global _bookmark_test_running
    if not await _require_admin_message(message):
        return
    if _trial_running or _case_trial_running or _model_trial_running or _bookmark_test_running:
        await message.answer("A bookmark test is already running.")
        return
    import shared_library
    import book_store
    import pdf_processor
    from aiogram.types import BufferedInputFile

    books = [(bid, b) for bid, b in shared_library.list_books().items() if b.get("pdf_path")][:25]
    _bookmark_test_running = True
    await message.answer(f"Checking bookmarks in {len(books)} specialty books. This takes a few minutes; "
                         "nothing is saved.")

    def one(book):
        pdf = book_store.ensure_local(book["pdf_path"])
        previews = pdf_processor.extract_page_previews(pdf)
        options = pdf_processor.bookmark_candidates(pdf, len(previews))
        got = pdf_processor.chapters_from_bookmarks(pdf, previews) if options else None
        return previews, options, got

    async def go():
        global _bookmark_test_running
        import html as _html
        rows, lines = [], []
        try:
            for bid, b in books:
                now = b.get("chapters") or []
                try:
                    previews, options, got = await asyncio.wait_for(asyncio.to_thread(one, b), timeout=300)
                except Exception as e:
                    lines.append(f"• {b['title'][:60]}: error {type(e).__name__}")
                    continue
                if not options:
                    verdict = "no usable bookmarks -> Sonnet"
                elif not got:
                    verdict = f"bookmarks ({len(options[0])}) rejected by the check -> Sonnet"
                else:
                    same = len({c['start_page'] for c in got} & {c['start_page'] for c in now})
                    verdict = f"{len(got)} chapters from bookmarks; now {len(now)}; same start page: {same}"
                lines.append(f"• {b['title'][:60]} ({len(previews)} pages): {verdict}")
                raw = {c["title"]: c["start_page"] for opt in options for c in opt}
                cols = (f"<td><pre>{_html.escape(_chapter_lines(now, previews))}</pre></td>"
                        f"<td><pre>{_html.escape(_chapter_lines(got or [], previews, raw))}</pre></td>")
                rows.append(f"<tr><td>{_html.escape(b['title'])}<br><small>{_html.escape(verdict)}</small></td>{cols}</tr>")
            report = ("<!doctype html><meta charset=utf-8><title>Bookmark test</title><style>body{font:13px system-ui}"
                      "td{border:1px solid #ccc;vertical-align:top;padding:6px}pre{white-space:pre-wrap;margin:0}</style>"
                      f"<p>Run {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}</p>"
                      "<table><tr><th>Book</th><th>Chapters now</th><th>From bookmarks</th></tr>" + "".join(rows) + "</table>")
            await message.answer_document(BufferedInputFile(report.encode("utf-8"), filename=time.strftime("bookmark_test_%Y%m%d_%H%M.html", time.gmtime())),
                                          caption="\n".join(lines)[:1000])
        except Exception:
            logger.exception("Bookmark test failed")
            await message.answer("The bookmark test failed; see the server logs.")
        finally:
            _bookmark_test_running = False

    asyncio.create_task(go())


# ---------------------------------------------------------------------
# 💾 Backups (backups.py): /backup makes one now and sends it here;
# /restore puts one back (from the bucket, or a backup file sent with
# /restore as its caption) and restarts the service.
# ---------------------------------------------------------------------

_backup_busy = False


@router.message(Command("backup"))
async def cmd_backup(message: Message):
    global _backup_busy
    if not await _require_admin_message(message):
        return
    import backups
    if not backups.configured():
        await message.answer("Backups are off: set BACKUP_KEY on Railway first.")
        return
    if _backup_busy:
        await message.answer("A backup or restore is already running.")
        return
    _backup_busy = True
    try:
        await message.answer("Making a backup…")
        result = await asyncio.to_thread(backups.run_backup, "manual")
        await backups.send_to_admins(
            message.bot, result,
            f"💾 Backup: {result['files']} files, {result['bytes'] // 1024} KB. Also saved in the bucket. "
            "Keep this file; restore with /restore.",
        )
    except Exception:
        logger.exception("Manual backup failed")
        await message.answer("The backup failed; see the server logs.")
    finally:
        _backup_busy = False


@router.message(Command("restore"))
async def cmd_restore(message: Message):
    if not await _require_admin_message(message):
        return
    import backups
    if not backups.configured():
        await message.answer("Backups are off: set BACKUP_KEY on Railway first.")
        return
    if message.document:
        if (message.document.file_size or 0) > backups.TELEGRAM_DOWNLOAD_LIMIT:
            await message.answer("Telegram lets bots download files up to 20 MB only. Pick the backup from "
                                 "the bucket list instead (send /restore with no file).")
            return
        buttons = [[InlineKeyboardButton(text="⚠️ Yes, restore this file", callback_data="restore:file")]]
        _restore_files[message.from_user.id] = message.document.file_id
        await message.answer(
            "Restore this backup file? Accounts, plans, credits and user data go back to that moment "
            "(a safety backup of the current state is made first), then the bot restarts.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        )
        return
    try:
        items = (await asyncio.to_thread(backups.list_bucket))[:10]
    except Exception:
        logger.exception("Listing backups failed")
        await message.answer("Couldn't list the backups in the bucket.")
        return
    if not items:
        await message.answer("No backups in the bucket yet. Send a backup file with /restore as its caption, "
                             "or make one with /backup.")
        return
    buttons = [[InlineKeyboardButton(
        text=f"{o['key'][len('backups/'):][:30]} · {max(1, o['size'] // 1024)} KB",
        callback_data=f"restore:b:{i}",
    )] for i, o in enumerate(items)]
    _restore_lists[message.from_user.id] = [o["key"] for o in items]
    await message.answer(
        "Pick a backup to restore (newest first). You'll be asked to confirm. You can also send a backup "
        "file with /restore as its caption.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )


_restore_lists: dict[int, list[str]] = {}
_restore_files: dict[int, str] = {}


@router.callback_query(F.data.startswith("restore:"))
async def cb_restore(callback: CallbackQuery):
    global _backup_busy
    if not await _require_admin_callback(callback):
        return
    import backups
    parts = callback.data.split(":")
    uid = callback.from_user.id
    if parts[1] == "b" and len(parts) == 3:
        keys = _restore_lists.get(uid) or []
        i = int(parts[2]) if parts[2].isdigit() else -1
        if not 0 <= i < len(keys):
            await callback.answer("That list is old; send /restore again.", show_alert=True)
            return
        await callback.answer()
        buttons = [[InlineKeyboardButton(text="⚠️ Yes, restore it", callback_data=f"restore:go:{i}")]]
        await callback.message.answer(
            f"Restore {keys[i][len('backups/'):]}? Accounts, plans, credits and user data go back to that "
            "moment (a safety backup of the current state is made first), then the bot restarts.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        )
        return
    if parts[1] not in ("go", "file"):
        await callback.answer()
        return
    if _backup_busy:
        await callback.answer("A backup or restore is already running.", show_alert=True)
        return
    _backup_busy = True
    await callback.answer()
    try:
        if parts[1] == "file":
            file_id = _restore_files.pop(uid, None)
            if not file_id:
                await callback.message.answer("Send the file again with /restore as its caption.")
                return
            buf = await callback.bot.download(file_id)
            blob, what = buf.read(), "the file you sent"
        else:
            keys = _restore_lists.get(uid) or []
            i = int(parts[2]) if len(parts) == 3 and parts[2].isdigit() else -1
            if not 0 <= i < len(keys):
                await callback.message.answer("That list is old; send /restore again.")
                return
            blob = await asyncio.to_thread(backups.download, keys[i])
            what = keys[i][len("backups/"):]
        await callback.message.answer("Saving a safety backup of the current state first…")
        safety = await asyncio.to_thread(backups.run_backup, "before-restore")
        count = await asyncio.to_thread(backups.restore_archive, blob)
        logger.warning("RESTORE: %d files from %s by admin %s (safety copy %s)", count, what, uid, safety["key"])
        await callback.message.answer(
            f"✅ Restored {count} files from {what}. The bot restarts now and is back in about a minute.\n"
            f"Safety copy of the state before: {os.path.basename(safety['key'])}"
        )
    except Exception as e:
        logger.exception("Restore failed")
        detail = str(e) if isinstance(e, backups.BackupError) else "see the server logs"
        await callback.message.answer(f"❌ Restore failed ({detail}). Nothing was restarted.")
        _backup_busy = False
        return
    # Every module reloads its state from disk on a fresh start; Railway restarts a process that exits with an error.
    await asyncio.sleep(2)
    os._exit(1)
