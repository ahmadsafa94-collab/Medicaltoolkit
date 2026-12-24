"""
Customer-facing "⭐ My Plan" panel: current plan (Basic / Pro / Max, see
config.TIERS) and what's left of it, where to buy or upgrade, and language
preference.

No payments are taken in this bot: plans and 📚 Requested Books are bought
through the sales bot (config.SALES_BOT_USERNAME), and the admin gives the
access.
"""

import asyncio
import logging
import time

from aiogram import Router, F
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

import admin_log
import book_requests
import language
import library
from telegram_helpers import md
import accounts
import subscriptions
import ui_text
from config import (
    ADMIN_USER_IDS,
    WEBAPP_URL,
    SALES_BOT_NAME,
    SALES_BOT_USERNAME,
    CREDIT_PACKS,
    SALE_DURATIONS,
    TIER_ORDER,
    TIERS,
)
from keyboards import cancel_kb, main_menu_kb, my_plan_kb, open_app_kb, sales_bot_kb

logger = logging.getLogger(__name__)

router = Router(name="customer_flow")

SALES_BOT = f"@{SALES_BOT_USERNAME}"


class CustomerStates(StatesGroup):
    awaiting_feedback_message = State()
    awaiting_support_message = State()


def _limit_text(limit) -> str:
    return "unlimited" if limit is None else str(limit)


def _plans_text() -> str:
    """The three plans side by side, with prices -- what the sales bot sells."""
    lines = ["*Plans* (tap Buy or upgrade below)"]
    for t in TIER_ORDER:
        info = TIERS[t]
        prices = " · ".join(f"{days // 30} mo ${p}" if days < 365 else f"1 yr ${p}"
                            for days, p in sorted(info["prices_usd"].items()) if days in SALE_DURATIONS)
        extras = [label for key, label in (("multi_book", "multi-book"), ("export", "export"))
                  if info.get(key)]
        lines.append(
            f"\n*{info['label']}* -- {prices}\n"
            f"  {info['monthly_credits']} AI credits a month ({info['blurb'].lower()}); "
            f"shelf of {_limit_text(info.get('shelf_books'))} books; "
            f"{info['devices']} device{'s' if info['devices'] != 1 else ''}"
            + (f"; {', '.join(extras)}" if extras else "")
        )
    lines.append(
        "\nA credit is a share of the AI's real cost: a question takes about 2, a chapter summary about 5. "
        "Credits refill every month on the day your plan started; at 0, AI pauses until the refill.\n"
        "*Extra credits* (don't expire while you have a plan): "
        + " · ".join(f"{p['credits']} for ${p['price_usd']}" for p in CREDIT_PACKS)
    )
    return "\n".join(lines)


def _plan_summary_text(user_id: int) -> str:
    sub = subscriptions.get_status(user_id)
    summary = subscriptions.usage_summary(user_id)
    tier = summary["tier"]

    lines = ["⭐ *My Plan*", "", f"Plan: {summary['label']}"]
    if tier in TIERS and sub.get("plan") == "premium" and sub.get("premium_until"):
        until = time.strftime("%Y-%m-%d", time.gmtime(sub["premium_until"]))
        lines.append(f"Valid until: {until}")
    if tier != "admin":
        lines.append("")
        credits = summary.get("credits")
        if credits and not credits.get("unlimited"):
            lines.extend(subscriptions.credit_bar_text(credits))
            case_cap = summary["limits"].get("cases")
            if case_cap is not None:
                lines.append(f"Patient practice cases today: {summary['usage'].get('cases', 0)}/{case_cap}")
        else:
            lines.append("Used so far:")
            for feature, limit in summary["limits"].items():
                used = summary["usage"].get(feature, 0)
                per = "this month" if summary["periods"][feature] == "month" else "today"
                cap = f"{used} (no limit)" if limit is None else f"{used}/{limit}"
                lines.append(f"  {subscriptions.FEATURE_LABELS[feature]} {per}: {cap}")
        # A standing cap on books currently on the shelf (deleting one frees
        # a slot). Paid 📚 Requested Books don't count, so this can read
        # "1/2" on a shelf that visibly holds more -- spelled out below.
        shelf_cap = summary["shelf_limit"]
        if shelf_cap is not None:
            counted = library.count_toward_shelf_limit(user_id)
            lines.append("")
            lines.append(f"Book Shelf: {counted}/{shelf_cap} books")
            if len(library.own_books(user_id)) > counted:
                lines.append("  (books you purchased don't count toward this)")
        missing = [subscriptions.TIER_FEATURE_LABELS[f] for f, on in summary["features"].items() if not on]
        if missing:
            lines.append("")
            lines.append("Not in your plan: " + ", ".join(m[0].lower() + m[1:] for m in missing) + ".")
        lines.append("")
        lines.append(_plans_text())
    lines.append("")
    lines.append(f"Language: {sub.get('language', 'English')}")
    return "\n".join(lines)


async def _send_to_admin(tg_bot, **kwargs):
    """
    A message for the admin is sent exactly as written: through the
    translation layer, the user's own words (a bug report, a payment
    problem, a /replyuser line) were rewritten by the AI before the admin
    read them -- and could be steered by what the user wrote.
    """
    with ui_text.untranslated():
        return await tg_bot.send_message(**kwargs)

@router.message(Command("myplan"))
async def cmd_my_plan(message: Message):
    await _show_plan(message.answer, accounts.data_uid(message.from_user.id))


async def _show_plan(answer_fn, user_id: int):
    import funnel
    funnel.record(user_id, "plans")   # 📊 My Plan lists the plans
    await answer_fn(
        _plan_summary_text(user_id),
        parse_mode="Markdown",
        reply_markup=my_plan_kb(SALES_BOT_USERNAME, SALES_BOT_NAME),
    )


@router.callback_query(F.data.startswith("dmove:"))
async def data_offer_answer(callback: CallbackQuery):
    """The answer to "bring your earlier books and notes into this account?" (webapp_api._offer_earlier_data)."""
    import data_migration
    _, choice, username = (callback.data.split(":", 2) + ["", ""])[:3]
    tg = callback.from_user.id
    username = accounts.current_name(username)
    acct = accounts.linked_account(tg)
    if not acct or acct["username"] != username:
        await callback.answer("You're no longer logged in to that account.", show_alert=True)
        return
    if choice == "y":
        stats = await asyncio.to_thread(data_migration.accept_offer, tg, username)
        text = (f"Done: {stats['books']} book(s) and your notes are now in {username}."
                if stats is not None else "They were already moved.")
    else:
        await asyncio.to_thread(data_migration.decline, tg, username)
        text = "Kept apart. You'll see them whenever you're logged out."
    await callback.answer()
    try:
        await callback.message.edit_text(text)
    except TelegramAPIError:
        pass


@router.callback_query(F.data.startswith("plan:buy:"))
async def handle_buy_plan(callback: CallbackQuery):
    """A "buy" button in an old My Plan message: the checkout, or the sales bot."""
    await callback.answer()
    await callback.message.answer(
        "Tap below to buy or upgrade.",
        reply_markup=my_plan_kb(SALES_BOT_USERNAME, SALES_BOT_NAME),
    )


@router.callback_query(F.data.startswith("bookreq:accept:"))
async def handle_book_accept(callback: CallbackQuery):
    await callback.answer()
    request_id = callback.data.split(":", 2)[2]
    record = book_requests.get_request(request_id)
    if record is None or record["user_id"] != callback.from_user.id:
        await callback.message.answer("This request isn't available anymore.")
        return
    if record["status"] != "quoted":
        await callback.message.answer(f"This request is '{record['status']}', not awaiting payment.")
        return

    # Bought in the sales bot; the admin delivers it here once it's paid
    # (/deliverbook takes a quoted request too).
    await callback.message.answer(
        f"To buy this book (${record['price_usd']:.2f}), open {SALES_BOT} and give it this request id:\n\n"
        f"{request_id}\n\nOnce it's paid, the admin delivers the book here.",
        reply_markup=sales_bot_kb(SALES_BOT_USERNAME, SALES_BOT_NAME),
    )

    from bot_instance import bot as tg_bot

    for admin_id in ADMIN_USER_IDS:
        try:
            await _send_to_admin(tg_bot,
                chat_id=admin_id,
                text=(
                    f"🛒 {record['who']} (id {record['user_id']}) accepted the ${record['price_usd']:.2f} quote for "
                    f"book request {request_id} and was sent to {SALES_BOT} to pay.\n\n"
                    f"Once it's paid, deliver it with: /deliverbook {request_id}"
                ),
            )
        except TelegramAPIError:
            logger.warning("Failed to notify admin %s of accepted book request %s", admin_id, request_id)


@router.callback_query(F.data.startswith("bookreq:decline:"))
async def handle_book_decline(callback: CallbackQuery):
    await callback.answer()
    request_id = callback.data.split(":", 2)[2]
    record = book_requests.get_request(request_id)
    if record is None or record["user_id"] != callback.from_user.id:
        await callback.message.answer("This request isn't available anymore.")
        return
    if record["status"] != "quoted":
        await callback.message.answer(f"This request is '{record['status']}' -- nothing to decline.")
        return

    book_requests.set_declined(request_id)
    await callback.message.answer("Declined -- no charge.")

    from bot_instance import bot as tg_bot

    for admin_id in ADMIN_USER_IDS:
        try:
            await _send_to_admin(tg_bot, 
                chat_id=admin_id,
                text=f"❌ {record['who']} declined the ${record['price_usd']:.2f} quote for book request {request_id}.",
            )
        except TelegramAPIError:
            logger.warning("Failed to notify admin %s of declined book request %s", admin_id, request_id)


@router.callback_query(F.data == "plan:contact_admin")
async def handle_contact_admin_prompt(callback: CallbackQuery):
    """"Pay another way" in an old My Plan message: the checkout has every method."""
    await callback.answer()
    await callback.message.answer(
        "Tap below to buy or upgrade: by card, crypto or your country's local payment method.",
        reply_markup=my_plan_kb(SALES_BOT_USERNAME, SALES_BOT_NAME),
    )


async def _prompt_feedback(answer_fn, state: FSMContext):
    if not ADMIN_USER_IDS:
        await answer_fn("This bot doesn't have an admin contact configured yet -- please try again later.")
        return
    await state.set_state(CustomerStates.awaiting_feedback_message)
    await answer_fn(
        "🐞 Describe the problem you ran into, or the feature you'd like to see, in one message -- "
        "the admin will get it and can message you back here.",
        reply_markup=cancel_kb(),
    )


@router.message(Command("feedback"))
async def cmd_feedback(message: Message, state: FSMContext):
    await _prompt_feedback(message.answer, state)


@router.message(Command("cancel"), CustomerStates.awaiting_feedback_message)
async def handle_feedback_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Cancelled.")


@router.message(CustomerStates.awaiting_feedback_message)
async def handle_feedback_send(message: Message, state: FSMContext):
    await state.clear()
    text = (message.text or "").strip()
    if not text:
        await message.answer("Empty message -- not sent.")
        return

    from bot_instance import bot as tg_bot

    user = message.from_user
    who = f"@{user.username}" if getattr(user, "username", None) else f"id {user.id}"

    admin_log.record_report(user.id, who, text)

    sent_to_any = False
    for admin_id in ADMIN_USER_IDS:
        try:
            await _send_to_admin(tg_bot, 
                chat_id=admin_id,
                text=(
                    f"🐞 Report/suggestion from {who} (id {user.id}):\n\n{text}\n\n"
                    f"Reply with: /replyuser {user.id} <your message>"
                ),
            )
            sent_to_any = True
        except TelegramAPIError:
            logger.warning("Failed to forward feedback message to admin %s", admin_id)

    if sent_to_any:
        await message.answer("Thanks -- sent to the admin.")
    else:
        await message.answer("Couldn't reach the admin right now, but it's logged for the admin to review -- please try again later too.")


async def _prompt_support(answer_fn, state: FSMContext):
    if not ADMIN_USER_IDS:
        await answer_fn("This bot doesn't have an admin contact configured yet -- please try again later.")
        return
    await state.set_state(CustomerStates.awaiting_support_message)
    await answer_fn(
        "🆘 Send your message and the admin will read it and reply to you here directly.",
        reply_markup=cancel_kb(),
    )


@router.message(Command("support"))
async def cmd_support(message: Message, state: FSMContext):
    await _prompt_support(message.answer, state)


@router.message(Command("cancel"), CustomerStates.awaiting_support_message)
async def handle_support_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Cancelled.")


@router.message(CustomerStates.awaiting_support_message)
async def handle_support_send(message: Message, state: FSMContext):
    await state.clear()
    text = (message.text or "").strip()
    if not text:
        await message.answer("Empty message -- not sent.")
        return

    from bot_instance import bot as tg_bot

    user = message.from_user
    who = f"@{user.username}" if getattr(user, "username", None) else f"id {user.id}"
    sent_to_any = False
    for admin_id in ADMIN_USER_IDS:
        try:
            await _send_to_admin(tg_bot, 
                chat_id=admin_id,
                text=(
                    f"🆘 Support request from {who} (id {user.id}):\n\n{text}\n\n"
                    f"Reply with: /replyuser {user.id} <your message>"
                ),
            )
            sent_to_any = True
        except TelegramAPIError:
            logger.warning("Failed to forward support message to admin %s", admin_id)

    if sent_to_any:
        await message.answer("Sent to the admin -- they'll message you here directly.")
    else:
        await message.answer("Couldn't reach the admin right now -- please try again later.")


# ---------------------------------------------------------------------------
# Terms of service
# ---------------------------------------------------------------------------

TERMS_TEXT = (
    "📄 Terms of Service\n\n"
    "1. A plan (Basic, Pro or Max) is a digital subscription to this bot's features for the period "
    "you buy, with that plan's monthly AI credits. Credits refill each month on the day the plan "
    "started; unused monthly credits don't carry over. When they run out, AI features pause until "
    "the refill unless you buy extra credits. It isn't renewed automatically -- you buy each period yourself.\n"
    f"2. Plans are bought in this bot's checkout, on medicaltoolkit.app or in @{SALES_BOT_USERNAME}; requested books in "
    f"@{SALES_BOT_USERNAME}. Payments are handled by Medic Accounts, which checks your receipt before the plan starts.\n"
    "3. This bot is an AI study aid for medical students. Its summaries, quizzes, answers and "
    "calculators can be wrong, and they are NOT medical advice -- never use them to diagnose or "
    "treat a patient; check against authoritative sources and your supervisors.\n"
    "4. 📚 Requested Books are priced individually and delivered by the admin after payment.\n"
    "5. Access may be suspended for abuse of the service, including sharing an account.\n\n"
    f"Questions about a purchase? Ask in @{SALES_BOT_USERNAME}."
)


@router.message(Command("terms"))
async def cmd_terms(message: Message):
    await message.answer(TERMS_TEXT)


@router.callback_query(F.data.in_({"plan:paysupport", "plan:history"}))
async def handle_old_payment_buttons(callback: CallbackQuery):
    """"Payment help" / "Payment history" in an old My Plan message: purchases are handled by the sales bot."""
    await callback.answer(f"Purchases and payment questions are handled in {SALES_BOT}.", show_alert=True)


@router.callback_query(F.data == "plan:referral")
async def handle_referral(callback: CallbackQuery):
    """The 🤝 Affiliate Program button in an old My Plan message: the program has ended."""
    await callback.answer("The affiliate program has ended.", show_alert=True)


async def _prompt_language(answer_fn):
    """Shared by the 🌐 Language main-menu button (bot.py) and the legacy plan:language callback below."""
    if not language.LANGUAGES_ENABLED:
        # An old keyboard can still carry the button while other languages are off.
        await answer_fn("The bot is in English only for now.")
        return
    await answer_fn(
        "🌐 Pick the language AI-generated content (summaries, quizzes, Ask-AI, drug answers) "
        "should be written in:",
        reply_markup=language.language_picker_kb(),
    )


@router.callback_query(F.data == "plan:language")
async def handle_language_prompt(callback: CallbackQuery):
    """
    Kept after 🌐 Language moved to the main menu: My Plan messages already
    sent carry this button, and an unhandled callback just spins and dies
    with no feedback at all. New My Plan panels no longer offer it.
    """
    await callback.answer()
    await _prompt_language(callback.message.answer)


@router.callback_query(F.data.startswith("lang:set:"))
async def handle_language_set(callback: CallbackQuery):
    lang = callback.data.split(":", 2)[2]
    # Button data can be forged: anything not offered would otherwise go
    # into an AI translation prompt and a whole new set of cache files.
    if lang not in language.SUPPORTED_LANGUAGES:
        await callback.answer()
        return
    subscriptions.set_language(accounts.data_uid(callback.from_user.id), lang)
    await callback.answer(f"Language set to {lang}.")

    # Translate the menu labels now, while the user is watching and a brief
    # wait makes sense, rather than on their next tap. Cached per language,
    # so only the first person to choose one ever waits; English is a no-op.
    if not ui_text.is_english(lang):
        status = await callback.message.answer("Changing the Language")
        # The menu labels are translated now, so the keyboard below is
        # already in the new language when it arrives.
        await asyncio.to_thread(ui_text.ensure_language, lang)
        try:
            await status.delete()
        except Exception:
            pass  # cosmetic only -- never worth failing the language change over

        # Everything else -- every fixed message and button caption in the
        # bot -- is translated in the background. Not awaited: it's a few
        # hundred strings and the user should not sit through it. Anything
        # they reach before its batch lands still translates on demand, so
        # the only difference is how long the bot feels slow for.
        asyncio.create_task(asyncio.to_thread(ui_text.warm_all_messages, lang))

    # The persistent keyboard only changes when a message carries a new one,
    # so it is re-sent here; otherwise the old language's buttons would sit
    # at the bottom of the chat until something else happened to replace them.
    await callback.message.answer(
        f"✅ The bot will now use {lang}.",
        reply_markup=open_app_kb(WEBAPP_URL, is_admin=subscriptions.is_admin(callback.from_user.id)),
    )


def register_customer_handlers(dp) -> None:
    dp.include_router(router)
