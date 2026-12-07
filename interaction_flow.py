"""
Multi-drug interaction checker.

The user adds drugs one by one, then every pair is checked against the
interaction database (interaction_db.py): fixed FDA-label statements, no AI
call. A typed name is matched against the database's own names and brands,
then against everyday names (paracetamol), then through the FDA label of
that name, and last through an AI guess that the user confirms ("Did you
mean X?") -- a typo or an unusual brand never gets added silently.

Same FSM-in-its-own-router pattern as renal_flow.py / calc_flow.py.
"""

import asyncio
import logging

from aiogram import Router, F
from aiogram.filters import Command
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

import ui_text
import interaction_ai
import interaction_db
import patients
import accounts
import subscriptions
import drug_lookup
from drug_lookup import lookup_drug
from keyboards import interaction_menu_kb, interaction_confirm_kb
from telegram_helpers import md_bold, send_long_text

logger = logging.getLogger(__name__)

router = Router(name="interaction_flow")


class InteractionStates(StatesGroup):
    collecting = State()


_NOT_A_COMMAND = F.text & ~F.text.startswith("/")

# Not a hard technical limit -- just a point past which the result is too
# long to read. Explained to the user rather than silently enforced.
MAX_DRUGS = 15

_LOOKUP_TIMEOUT_SECONDS = 25
_RESOLVE_TIMEOUT_SECONDS = 15
_ANALYZE_TIMEOUT_SECONDS = 60


@router.message(Command("interactions"))
async def cmd_interactions(message: Message, state: FSMContext):
    await state.set_state(InteractionStates.collecting)
    await state.update_data(drugs=[], pending=None)
    await message.answer(
        "🔀 *Drug Interaction Checker*\n\n"
        "Type a drug name to add it to the list -- generic or brand name, and it's fine if the "
        "spelling isn't perfect. When you have at least 2, tap *Check Interactions*: every pair is "
        "checked against FDA prescribing-label text, with severity, what to do, and the source. "
        "Each drug's alcohol, food, lab-test, pregnancy and breastfeeding warnings are listed too.\n\n"
        "⚠️ A pair is flagged when one drug's label names the other drug, its class, or a shared "
        "mechanism. \"No interaction found\" means the label texts don't mention it -- it is *not* proof "
        "of safety. Confirm with a pharmacist before acting on this.",
        parse_mode="Markdown",
        reply_markup=interaction_menu_kb(0),
    )


@router.message(Command("cancel"), InteractionStates.collecting)
async def cmd_cancel_interactions(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Cancelled.")


@router.callback_query(F.data == "ix:cancel")
async def handle_ix_cancel(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.answer()
    await callback.message.answer("Cancelled.")


async def _require_flow_data(callback_or_message, state: FSMContext) -> dict | None:
    data = await state.get_data()
    if data.get("drugs") is None:
        await state.clear()
        text = "This session expired. Run /interactions again."
        if isinstance(callback_or_message, CallbackQuery):
            await callback_or_message.message.answer(text)
        else:
            await callback_or_message.answer(text)
        return None
    return data


@router.callback_query(F.data == "ix:remove_last")
async def handle_ix_remove_last(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    data = await _require_flow_data(callback, state)
    if data is None:
        return

    drugs = data["drugs"]
    if not drugs:
        await callback.message.answer("No drugs to remove.")
        return

    removed = drugs.pop()
    await state.update_data(drugs=drugs)
    await callback.message.answer(
        f"Removed {removed['name']}. {_list_line(drugs)}",
        reply_markup=interaction_menu_kb(len(drugs)),
    )


@router.callback_query(F.data == "ix:check")
async def handle_ix_check(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    data = await _require_flow_data(callback, state)
    if data is None:
        return

    drugs = data["drugs"]
    if len(drugs) < 2:
        await callback.message.answer("Add at least 2 drugs before checking interactions.")
        return

    try:
        subscriptions.consume(accounts.data_uid(callback.from_user.id), "interactions")
    except subscriptions.QuotaExceeded as e:
        await callback.message.answer(str(e))
        return

    status = await callback.message.answer("Processing...")
    try:
        result = await asyncio.wait_for(
            asyncio.to_thread(interaction_db.check, [{"id": d["id"], "name": d["name"]} for d in drugs]),
            timeout=_ANALYZE_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        subscriptions.refund(accounts.data_uid(callback.from_user.id), "interactions")
        await status.edit_text("That took too long and wasn't counted. Please try again.")
        return
    except Exception:
        logger.exception("Unexpected error checking interactions for %s", [d["name"] for d in drugs])
        subscriptions.refund(accounts.data_uid(callback.from_user.id), "interactions")
        await status.edit_text("Something went wrong checking interactions (not counted). Please try again.")
        return

    try:
        await status.delete()
    except Exception:
        pass  # not critical if the "Processing..." message can't be deleted (e.g. already gone)

    with ui_text.untranslated():  # the labels' own English wording, shown as written
        ok = True
        for chunk in interaction_db.to_telegram_chunks(result):
            ok = await send_long_text(callback.message.answer, chunk) and ok
    if not ok:
        await callback.message.answer("Couldn't send the results (Telegram rejected the message).")


async def _add(answer_fn, edit_fn, state: FSMContext, drugs: list[dict], entry: dict) -> None:
    """Shared "actually add this drug" step, used by both the direct-match and the confirmed-guess paths."""
    if any(d["id"] == entry["id"] for d in drugs):
        await edit_fn(f"{entry['name']} is already in the list.")
        return

    drugs.append({"id": entry["id"], "name": entry["name"]})
    await state.update_data(drugs=drugs, pending=None)

    await edit_fn(f"✅ Added {entry['name']}. {_list_line(drugs)}")
    prompt = "Add another, or tap an option below:"
    if len(drugs) >= 2:
        prompt = "Add another, or tap 'Check Interactions' when ready:"
    await answer_fn(prompt, reply_markup=interaction_menu_kb(len(drugs)))


async def _find(raw_name: str) -> dict | None:
    """The database's drug for a typed name: its own names, everyday names, then the FDA label's generic name."""
    found = await asyncio.to_thread(interaction_db.resolve_any, raw_name, patients.ALIASES.get(raw_name.lower()))
    if found is None:
        try:
            sections = await asyncio.wait_for(lookup_drug(raw_name), timeout=_LOOKUP_TIMEOUT_SECONDS)
            found = interaction_db.resolve_any(sections.get("_generic"), sections.get("_name"))
        except Exception:
            found = None
    return found


@router.message(InteractionStates.collecting, _NOT_A_COMMAND)
async def handle_ix_add_drug(message: Message, state: FSMContext):
    data = await _require_flow_data(message, state)
    if data is None:
        return

    drugs = data["drugs"]
    raw_name = message.text.strip()
    if not raw_name:
        return

    if len(drugs) >= MAX_DRUGS:
        await message.answer(
            f"That's {MAX_DRUGS} drugs already -- checking every one beyond that produces a wall "
            "of text nobody will read. Remove one first if you want to add another, or check interactions now.",
            reply_markup=interaction_menu_kb(len(drugs)),
        )
        return

    if drug_lookup.name_too_long(raw_name):
        await message.answer(drug_lookup.TOO_LONG_MESSAGE)
        return
    status_msg = await message.answer(f"Looking up {raw_name}...")

    async def _edit(text: str, **kwargs):
        await status_msg.edit_text(text, **kwargs)

    try:
        found = await _find(raw_name)
    except Exception:
        logger.exception("Interaction-checker lookup failed for '%s'", raw_name)
        await status_msg.edit_text(f"Lookup failed for {raw_name}. Please try again.")
        return
    if found is not None:
        await _add(message.answer, _edit, state, drugs, found)
        return

    # No direct match -- offer the closest names in the database, or ask
    # Claude what real drug this was likely meant to be (a typo, a brand
    # from another country). Never auto-added: the user confirms the guess.
    candidate = None
    close = await asyncio.to_thread(interaction_db.search, raw_name, 1)
    if close:
        candidate = close[0]
    else:
        await status_msg.edit_text(f"Couldn't match '{raw_name}' directly. Checking for a likely match...")
        try:
            guess = await asyncio.wait_for(
                asyncio.to_thread(interaction_ai.resolve_drug_name, raw_name), timeout=_RESOLVE_TIMEOUT_SECONDS,
            )
        except Exception:
            logger.exception("interaction_ai.resolve_drug_name failed for '%s'", raw_name)
            guess = None
        if guess:
            try:
                candidate = await _find(guess)
            except Exception:
                candidate = None

    if candidate is None:
        await status_msg.edit_text(
            f"'{raw_name}' isn't in the interaction database, and I couldn't confidently guess what you meant. "
            "Try the plain generic name (e.g. 'amoxicillin' rather than 'Amoxil 500mg')."
        )
        return

    await state.update_data(pending={"id": candidate["id"], "name": candidate["name"]})
    await status_msg.edit_text(
        f"Did you mean *{md_bold(candidate['name'])}*?", parse_mode="Markdown", reply_markup=interaction_confirm_kb()
    )


@router.callback_query(F.data == "ix:confirm:yes", InteractionStates.collecting)
async def handle_ix_confirm_yes(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    data = await _require_flow_data(callback, state)
    if data is None:
        return

    pending = data.get("pending")
    if not pending:
        await callback.message.answer("Nothing pending to confirm -- type a drug name to add it.")
        return

    drugs = data["drugs"]

    async def _edit(text: str, **kwargs):
        await callback.message.answer(text, **kwargs)

    if pending.get("id") is None:
        await callback.message.answer("That one expired -- type the drug name again.")
        return
    await _add(callback.message.answer, _edit, state, drugs, pending)


@router.callback_query(F.data == "ix:confirm:no", InteractionStates.collecting)
async def handle_ix_confirm_no(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await state.update_data(pending=None)
    await callback.message.answer("Okay -- type the drug name again, spelled differently, or try a generic name.")


def _list_line(drugs: list[dict]) -> str:
    if not drugs:
        return "List is now empty."
    return "Current list: " + ", ".join(d["name"] for d in drugs)


def register_interaction_handlers(dp) -> None:
    dp.include_router(router)
