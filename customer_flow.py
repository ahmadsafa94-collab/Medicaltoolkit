"""
Customer-facing "⭐ My Plan" panel: current plan (Basic / Pro / Max, see
config.TIERS) and what's left of it, where to buy or upgrade, payment
history, referrals, and language preference.

No payments are taken in this bot: plans and 📚 Requested Books are bought
through the sales bot (config.SALES_BOT_USERNAME), and the admin gives the
access. Telegram Stars payments made before that are still on record and
can still be refunded (/refund, /paysupport).
"""

import asyncio
import logging
import time

from aiogram import Router, F
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message, PreCheckoutQuery

import admin_log
import book_requests
import language
import library
from telegram_helpers import md
import subscriptions
import ui_text
from config import (
    ADMIN_USER_IDS,
    WEBAPP_URL,
    REFERRAL_BONUS_DAYS,
    SALES_BOT_NAME,
    SALES_BOT_USERNAME,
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
    awaiting_paysupport_message = State()


def _limit_text(limit) -> str:
    return "unlimited" if limit is None else str(limit)


def _plans_text() -> str:
    """The three plans side by side, with prices -- what the sales bot sells."""
    lines = ["*Plans* (buy or upgrade in " + md(SALES_BOT) + ")"]
    for t in TIER_ORDER:
        info = TIERS[t]
        d = info["daily"]
        prices = " · ".join(f"{days // 30} mo ${p}" if days < 365 else f"1 yr ${p}"
                            for days, p in sorted(info["prices_usd"].items()))
        extras = [label for key, label in (("multi_book", "multi-book"), ("lexicomp", "Lexicomp"), ("export", "export"))
                  if info.get(key)]
        lines.append(
            f"\n*{info['label']}* -- {prices}\n"
            f"  {_limit_text(d.get('questions'))} AI questions, {_limit_text(d.get('summaries'))} summaries/quizzes/flashcard sets a day; "
            f"{_limit_text(info['monthly'].get('books'))} book uploads a month; "
            f"shelf of {_limit_text(info.get('shelf_books'))} books; "
            f"{info['devices']} device{'s' if info['devices'] != 1 else ''}"
            + (f"; {', '.join(extras)}" if extras else "")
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
    await _show_plan(message.answer, message.from_user.id)


async def _show_plan(answer_fn, user_id: int):
    await answer_fn(
        _plan_summary_text(user_id),
        parse_mode="Markdown",
        reply_markup=my_plan_kb(SALES_BOT_USERNAME, SALES_BOT_NAME),
    )


@router.callback_query(F.data.startswith("plan:buy:"))
async def handle_buy_plan(callback: CallbackQuery):
    """A Stars "buy" button in an old My Plan message: plans are sold in the sales bot now."""
    await callback.answer()
    await callback.message.answer(
        f"Plans are sold in {SALES_BOT} now -- tap below to buy or upgrade.",
        reply_markup=sales_bot_kb(SALES_BOT_USERNAME, SALES_BOT_NAME),
    )


@router.pre_checkout_query()
async def handle_pre_checkout(pre_checkout_query: PreCheckoutQuery):
    """
    No payments are taken in this bot any more. An invoice sent before that
    change can still be tapped; refusing it here means Telegram charges
    nothing.
    """
    logger.info("Refused pre-checkout from %s for %s (payments moved to the sales bot)",
                pre_checkout_query.from_user.id, pre_checkout_query.invoice_payload)
    await pre_checkout_query.answer(
        ok=False,
        error_message=f"Payments aren't taken here any more -- you haven't been charged. Buy in {SALES_BOT}.",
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
    """"Pay another way" in an old My Plan message: every purchase goes through the sales bot now."""
    await callback.answer()
    await callback.message.answer(
        f"All plans are sold in {SALES_BOT} -- tap below to buy or upgrade.",
        reply_markup=sales_bot_kb(SALES_BOT_USERNAME, SALES_BOT_NAME),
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
# Payment support, terms, refunds -- what Telegram's Stars rules require of a
# bot that sells digital goods: a /paysupport command, a /terms command, and
# the ability to refund (Bot API refundStarPayment).
# ---------------------------------------------------------------------------

TERMS_TEXT = (
    "📄 Terms of Service\n\n"
    "1. A plan (Basic, Pro or Max) is a digital subscription to this bot's features for the period "
    "you buy, with the daily and monthly limits of that plan. It isn't renewed automatically -- you "
    "buy each period yourself. Use is subject to fair use: very heavy use may be answered by a "
    "lighter AI model until the month ends.\n"
    f"2. Plans and requested books are bought only through @{SALES_BOT_USERNAME}. This bot takes no "
    "payments and never sees your payment details.\n"
    "3. This bot is an AI study aid for medical students. Its summaries, quizzes, answers and "
    "calculators can be wrong, and they are NOT medical advice -- never use them to diagnose or "
    "treat a patient; check against authoritative sources and your supervisors.\n"
    "4. 📚 Requested Books are priced individually and delivered by the admin after payment.\n"
    "5. Refunds: if something went wrong with a purchase, ask through /paysupport within a "
    "reasonable time (ideally within 14 days). Refunds are given at the admin's discretion; refunded "
    "plan time is removed.\n"
    "6. Access may be suspended for abuse of the service.\n\n"
    "Questions about a payment? Use /paysupport."
)


@router.message(Command("terms"))
async def cmd_terms(message: Message):
    await message.answer(TERMS_TEXT)


@router.message(Command("paysupport"))
async def cmd_pay_support(message: Message, state: FSMContext):
    """
    Same shape as /support (one message, forwarded to every admin, answered
    with /replyuser), but in its own state so the admin sees it's about a
    payment and gets the user's recent charge ids ready to pass to /refund
    -- the one thing they'd otherwise have to ask the user for.
    """
    if not ADMIN_USER_IDS:
        await message.answer("This bot doesn't have an admin contact configured yet -- please try again later.")
        return
    await state.set_state(CustomerStates.awaiting_paysupport_message)
    await message.answer(
        "💳 Payment support\n\n"
        "Describe the problem with your payment in one message -- what you bought, roughly when, and "
        "what went wrong (e.g. paid but your plan didn't activate, charged twice, want a refund). "
        "The admin will read it and reply to you here.\n\n"
        "Refund rules are in /terms.",
        reply_markup=cancel_kb(),
    )


@router.callback_query(F.data == "plan:paysupport")
async def handle_plan_paysupport(callback: CallbackQuery, state: FSMContext):
    """⭐ My Plan's "🆘 Payment help / refunds" button -- same flow as /paysupport."""
    await callback.answer()
    await cmd_pay_support(callback.message, state)


@router.message(Command("cancel"), CustomerStates.awaiting_paysupport_message)
async def handle_pay_support_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Cancelled.")


def _recent_charges_text(user_id: int, limit: int = 5) -> str:
    """The user's latest Stars payments with their charge ids, for the admin's /paysupport copy."""
    payments = [
        p for p in subscriptions.get_status(user_id).get("payments", [])
        if p.get("charge_id") and p.get("source") != "refund"
    ]
    if not payments:
        return "No Stars payments with a charge id on file."
    lines = ["Recent payments:"]
    for p in sorted(payments, key=lambda p: p["ts"], reverse=True)[:limit]:
        when = time.strftime("%Y-%m-%d", time.gmtime(p["ts"]))
        refunded = " [REFUNDED]" if p.get("refunded_at") else ""
        lines.append(f"  {when} {p['stars']} Stars ({p.get('source', 'stars')}){refunded}\n    {p['charge_id']}")
    return "\n".join(lines)


@router.message(CustomerStates.awaiting_paysupport_message)
async def handle_pay_support_send(message: Message, state: FSMContext):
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
                    f"💳 Payment support request from {who} (id {user.id}):\n\n{text}\n\n"
                    f"{_recent_charges_text(user.id)}\n\n"
                    f"Reply with: /replyuser {user.id} <your message>\n"
                    f"Refund with: /refund {user.id} <charge_id>"
                ),
            )
            sent_to_any = True
        except TelegramAPIError:
            logger.warning("Failed to forward payment-support message to admin %s", admin_id)

    if sent_to_any:
        await message.answer("Sent to the admin -- they'll message you here directly.")
    else:
        await message.answer("Couldn't reach the admin right now -- please try again later.")


@router.message(Command("refund"))
async def cmd_refund(message: Message):
    """
    /refund <user_id> <telegram_payment_charge_id> -- admin only. Refunds a
    Stars payment through Telegram first, and only once Telegram confirms
    takes back what it bought (subscriptions.record_refund: the Premium days
    for a plan; a 📚 book request goes to "refunded"), so a refund Telegram
    rejects (wrong id, already refunded) never costs the user anything.

    A charge id that isn't in the user's history is still sent to Telegram
    -- payments from before charge ids were stored aren't on file -- but
    nothing can be taken back automatically then, and the reply says so.
    """
    if not subscriptions.is_admin(message.from_user.id):
        await message.answer("This isn't available to you.")
        return

    parts = (message.text or "").split()
    if len(parts) != 3:
        await message.answer("Usage: /refund <user_id> <telegram_payment_charge_id>")
        return
    try:
        user_id = int(parts[1])
    except ValueError:
        await message.answer("The user id must be a number. Usage: /refund <user_id> <telegram_payment_charge_id>")
        return
    charge_id = parts[2]

    original = subscriptions.find_payment(user_id, charge_id)
    if original is not None and original.get("refunded_at"):
        when = time.strftime("%Y-%m-%d", time.gmtime(original["refunded_at"]))
        await message.answer(f"That payment was already refunded on {when}.")
        return

    from bot_instance import bot as tg_bot

    try:
        await tg_bot.refund_star_payment(user_id=user_id, telegram_payment_charge_id=charge_id)
    except TelegramAPIError as e:
        logger.warning("refund_star_payment failed for user %s charge %s: %s", user_id, charge_id, e)
        await message.answer(f"Telegram refused the refund: {e}\n\nNothing was changed on the user's plan.")
        return

    original = subscriptions.record_refund(user_id, charge_id)
    if original is None:
        summary = (
            f"✅ Refunded charge {charge_id} for user {user_id}. That charge isn't in their payment "
            "history, so nothing was revoked automatically -- adjust their plan by hand if needed."
        )
    else:
        source = original.get("source", "")
        summary = f"✅ Refunded {original.get('stars')} Stars to user {user_id}."
        if source.startswith("bookreq_"):
            request_id = source[len("bookreq_"):]
            record = book_requests.get_request(request_id)
            # Only the payment that actually moved the request to "paid"
            # refunds the request; refunding an accidental second payment
            # leaves the first one's paid/delivered status alone.
            if record is not None and record.get("charge_id") == charge_id:
                book_requests.set_refunded(request_id)
                summary += f" Book request {request_id} is now marked refunded."
                if record.get("status") == "delivered":
                    summary += " (It was already delivered -- the PDF stays on their shelf.)"
            else:
                summary += f" Book request {request_id} was left as it was (this wasn't its paying charge)."
        elif original.get("days", 0) > 0:
            summary += f" Removed {original['days']} days of Premium."
            if not subscriptions.is_premium(user_id):
                summary += " They're now on the free plan."

    await message.answer(summary)

    try:
        await tg_bot.send_message(
            chat_id=user_id,
            text="💳 Your payment has been refunded -- the Stars are back in your Telegram account.",
        )
    except TelegramAPIError:
        logger.warning("Failed to notify user %s of their refund", user_id)


@router.callback_query(F.data == "plan:referral")
async def handle_referral(callback: CallbackQuery):
    await callback.answer()
    user_id = callback.from_user.id
    payload = subscriptions.get_referral_link_payload(user_id)

    from bot_instance import bot as tg_bot
    bot_info = await tg_bot.get_me()

    link = f"https://t.me/{bot_info.username}?start={payload}"
    stats = subscriptions.get_referral_stats(user_id)
    await callback.message.answer(
        "🤝 *Affiliate Program*\n\n"
        f"Share your link: {md(link)}\n\n"
        f"Every friend who signs up through it and becomes Premium for the first time earns you BOTH "
        f"{REFERRAL_BONUS_DAYS} free days of Premium -- no limit on how many times this can happen, so "
        "the more people you bring in, the more free Premium you build up.\n\n"
        "📊 *Your stats*\n"
        f"Joined via your link: {stats['referred_count']}\n"
        f"Converted to Premium: {stats['converted_count']}\n"
        f"Bonus days earned so far: {stats['bonus_days_earned']}",
        parse_mode="Markdown",
    )


@router.callback_query(F.data == "plan:history")
async def handle_history(callback: CallbackQuery):
    await callback.answer()
    sub = subscriptions.get_status(callback.from_user.id)
    payments = sub.get("payments", [])
    if not payments:
        await callback.message.answer("🧾 No payments on file yet.")
        return
    lines = ["🧾 *Payment history*", ""]
    for p in sorted(payments, key=lambda p: p["ts"], reverse=True)[:20]:
        when = time.strftime("%Y-%m-%d", time.gmtime(p["ts"]))
        source = p.get("source", "stars")
        if source == "refund":
            lines.append(f"{when} -- refund of {-p['stars']} Stars")
        elif source.startswith("bookreq_"):
            lines.append(f"{when} -- {p['stars']} Stars (requested book)")
        else:
            lines.append(f"{when} -- {p['stars']} Stars ({p['days']} days, {md(source)})")
    await callback.message.answer("\n".join(lines), parse_mode="Markdown")


async def _prompt_language(answer_fn):
    """Shared by the 🌐 Language main-menu button (bot.py) and the legacy plan:language callback below."""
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
    subscriptions.set_language(callback.from_user.id, lang)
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
