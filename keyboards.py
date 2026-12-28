"""
Fixed (persistent) keyboard shown at the bottom of the chat, plus the
inline-search trigger button used for drug-name autocomplete.
"""

from aiogram.filters import Filter
from aiogram.types import (
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    KeyboardButton,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    WebAppInfo,
)

import language as _language
import ui_text


def data_offer_kb(username: str) -> InlineKeyboardMarkup:
    """After a Telegram login: bring this Telegram account's earlier books and notes into the account, or keep them apart."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📥 Bring them into this account", callback_data=f"dmove:y:{username}")],
        [InlineKeyboardButton(text="Keep them apart", callback_data=f"dmove:n:{username}")],
    ])


CHANNEL_URL = "https://t.me/medical_toolkit"


def open_app_kb(webapp_url: str, is_admin: bool = False, label: str = "📚 Open Medical Toolkit") -> InlineKeyboardMarkup:
    """
    The bot's only menu: one button that opens the mini app (where every
    feature lives), one to the Telegram channel with the how-to videos
    (owner, 28 Dec 2026), plus the admin panel for admins. Replaces the old fixed
    keyboard at the bottom of the chat.
    """
    rows = []
    if webapp_url:
        rows.append([InlineKeyboardButton(text=label, web_app=WebAppInfo(url=webapp_url))])
    rows.append([InlineKeyboardButton(text="🎬 How it works: our channel", url=CHANNEL_URL)])
    if is_admin:
        rows.append([InlineKeyboardButton(text="⚙️ Admin panel", callback_data="open_admin_panel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def remove_fixed_keyboard(message: Message) -> None:
    """
    Take away the old fixed keyboard a user may still have: Telegram only
    removes it when a message carries ReplyKeyboardRemove, so a one-off
    message does that and is deleted straight away.
    """
    try:
        tmp = await message.answer("…", reply_markup=ReplyKeyboardRemove())
        await tmp.delete()
    except Exception:
        pass


class ButtonText(Filter):
    """
    Matches a main-menu button in ANY language.

    Replaces `F.text == BTN_X`, which breaks the moment labels are
    translated: a reply-keyboard button IS its text, so a Persian user taps
    "🧠 ابزار مطالعه" and an equality check against the English constant
    never fires. ui_text.canonical() maps any known translation back to the
    English original, and anything unrecognized passes through unchanged --
    so ordinary typed text still reaches the handlers it always did.
    """

    def __init__(self, button: str):
        self.button = button

    async def __call__(self, message: Message) -> bool:
        return bool(message.text) and ui_text.canonical(message.text) == self.button

BTN_SHELF = "📚 BOOK SHELF"
BTN_DRUGS_INFO = "💊 Drugs Info"
BTN_CALCULATORS = "🧮 Calculators"
BTN_STUDY_TOOLS = "🧠 Study Tools"
BTN_MY_PLAN = "⭐ My Plan"
BTN_LANGUAGE = "🌐 Language"
BTN_ADMIN = "🛠 Admin Panel"
BTN_FEEDBACK = "🐞 Report a problem / Give Feedback"
BTN_SUPPORT = "🆘 Support"


def main_menu_kb(webapp_url: str = "", is_admin: bool = False, language: str | None = None) -> ReplyKeyboardMarkup:
    """
    Built as a function (not a module-level constant) so the Book Shelf row
    can be left out entirely when webapp_url isn't configured yet.

    This is the bot's single surface for "what can I do here". Deliberately
    small: almost everything that used to be its own fixed-keyboard button
    now lives one tap deeper, under one of two inline submenus, so this top
    level stays scannable as more features get added:

      - BTN_DRUGS_INFO opens drugs_info_kb() below: drug interactions and
        Drug LookUp.
      - BTN_STUDY_TOOLS opens study_tools_kb() below: flashcards, the PDF
        splitter, notes, Ask My Books, and bookmarks.

    BTN_CALCULATORS has no submenu and goes straight to the calculator
    list.

    BTN_SHELF ("📚 BOOK SHELF") is deliberately first and alone on its own
    row -- the closest a plain-text ReplyKeyboardMarkup button (no bold/size
    control in the Bot API) can get to looking "big" is a full-width row of
    its own with no sibling button splitting it, plus the all-caps label.
    BTN_MY_PLAN opens the customer subscription panel (customer_flow.py), and
    BTN_LANGUAGE sits beside it -- the language of AI-generated content is a
    per-user setting like the plan itself, and it lives out here rather than
    buried inside My Plan because it's the one setting a non-English user
    needs to find BEFORE anything else makes sense to them.
    BTN_ADMIN only appears for Telegram user ids in config.ADMIN_USER_IDS
    (admin_flow.py) -- and for those same ids, subscriptions.is_premium()
    always returns True, so nothing under either submenu is ever
    quota-limited or gated behind Premium for an admin. BTN_FEEDBACK opens
    the same "message the admin" prompt as /feedback (customer_flow.py's
    _prompt_feedback) for reporting a bug or suggesting something -- logged
    durably (admin_log.record_report) as well as forwarded live, so it backs
    the admin panel's "🐞 Reported problems" view. BTN_SUPPORT
    (bot.py's btn_support) opens a direct Telegram chat with the admin (a
    URL button, config.SUPPORT_ADMIN_USERNAME) when that's configured, or
    falls back to the same live-forward prompt as Report a problem
    (customer_flow.py's _prompt_support) when it isn't.

    IMPORTANT: the Book Shelf button here is a PLAIN text button, not a
    `web_app` KeyboardButton. An earlier version attached web_app directly
    to this reply-keyboard button, which is the officially-documented way
    to launch a Mini App -- but confirmed in production (Android, Telegram
    9.6) that Telegram sends an empty initData for a web_app launched from
    a custom reply keyboard, while a web_app button attached to an actual
    message (an InlineKeyboardButton) works correctly. Tapping this button
    now just triggers open_book_shelf() in bot.py, which sends a fresh
    message with a real inline web_app button -- see that handler for the
    actual Mini App launch. The bot's Chat Menu Button (set once at startup
    via bot.set_chat_menu_button, also a web_app launch) is the other,
    redundant, confirmed-working entry point.
    """
    def btn(label: str) -> KeyboardButton:
        return KeyboardButton(text=ui_text.t(language, label))

    rows = []
    if webapp_url:
        rows.append([btn(BTN_SHELF)])
    rows.append([btn(BTN_DRUGS_INFO), btn(BTN_CALCULATORS)])
    rows.append([btn(BTN_STUDY_TOOLS)])
    # 🌐 Language only while other languages are switched on (language.LANGUAGES_ENABLED).
    rows.append([btn(BTN_MY_PLAN), btn(BTN_LANGUAGE)] if _language.LANGUAGES_ENABLED else [btn(BTN_MY_PLAN)])
    rows.append([btn(BTN_SUPPORT)])
    rows.append([btn(BTN_FEEDBACK)])
    if is_admin:
        rows.append([btn(BTN_ADMIN)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True, is_persistent=True)


def drug_sections_kb(cache_id: str, sections_available: list[tuple[str, str, str]]) -> InlineKeyboardMarkup:
    """
    Buttons for each available label section (Dosage, Contraindications, etc.)
    plus a 'show everything' option. Tapping one sends just that section.
    sections_available: list of (concept_key, field_label, emoji) tuples.
    """
    rows = []
    row = []
    for concept, field_label, emoji in sections_available:
        row.append(
            InlineKeyboardButton(
                text=f"{emoji} {field_label}",
                callback_data=f"sec:{cache_id}:{concept}",
            )
        )
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)

    rows.append([InlineKeyboardButton(text="📋 Show everything", callback_data=f"sec:{cache_id}:_all")])
    rows.append([InlineKeyboardButton(text="🤖 Ask AI about this drug", callback_data=f"dqa:ask:{cache_id}")])
    rows.append([InlineKeyboardButton(text="🧮 Calculate dose by renal function", callback_data=f"rc:start:{cache_id}")])
    rows.append([InlineKeyboardButton(text="🔖 Bookmark this drug", callback_data=f"bm:add:{cache_id}")])
    rows.append([InlineKeyboardButton(text="📄 Export as PDF", callback_data=f"pdfexp:{cache_id}")])

    return InlineKeyboardMarkup(inline_keyboard=rows)


def recent_list_kb(names: list[str], source: str) -> InlineKeyboardMarkup:
    """
    Tap-to-relookup buttons for /recent and /bookmarks. source is "recent" or
    "bookmark" -- the handler re-fetches that list by index at tap time
    (rather than encoding the drug name itself in callback_data), so a long
    combination-drug name can never blow past Telegram's 64-byte
    callback_data limit.
    """
    rows = [
        [InlineKeyboardButton(text=name, callback_data=f"redo:{source}:{i}")]
        for i, name in enumerate(names)
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def renal_mode_kb() -> InlineKeyboardMarkup:
    """
    First step of the renal-calculator flow: either the user already has a
    lab value (eGFR or CrCl -- these are NOT the same measurement, so which
    one matters), or wants the bot to calculate one from patient parameters.
    """
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💧 I know the eGFR (mL/min/1.73m²)", callback_data="rc:mode:egfr_direct")],
            [InlineKeyboardButton(text="💧 I know the CrCl (mL/min)", callback_data="rc:mode:crcl_direct")],
            [InlineKeyboardButton(text="🧮 Calculate eGFR (CKD-EPI)", callback_data="rc:mode:egfr_calc")],
            [InlineKeyboardButton(text="🧮 Calculate CrCl (Cockcroft-Gault)", callback_data="rc:mode:crcl_calc")],
            [InlineKeyboardButton(text="❌ Cancel", callback_data="rc:cancel")],
        ]
    )


def renal_sex_kb() -> InlineKeyboardMarkup:
    """Sex selection -- required as a direct input by both the CKD-EPI and Cockcroft-Gault equations."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Male", callback_data="rc:sex:M"),
                InlineKeyboardButton(text="Female", callback_data="rc:sex:F"),
            ],
            [InlineKeyboardButton(text="❌ Cancel", callback_data="rc:cancel")],
        ]
    )


def renal_unit_kb() -> InlineKeyboardMarkup:
    """
    Serum creatinine unit selection. US labs typically report mg/dL; many
    other countries (including Lebanon) report umol/L -- these differ by a
    factor of ~88.4, so getting this wrong would badly skew the result.
    """
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="mg/dL (US-style)", callback_data="rc:unit:mgdl"),
                InlineKeyboardButton(text="µmol/L (SI/most other countries)", callback_data="rc:unit:umol"),
            ],
            [InlineKeyboardButton(text="❌ Cancel", callback_data="rc:cancel")],
        ]
    )


def renal_cancel_kb() -> InlineKeyboardMarkup:
    """Just a cancel button, shown alongside plain-text entry prompts (age, weight, creatinine, direct value)."""
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Cancel", callback_data="rc:cancel")]])


def calc_menu_kb(calculators: list[tuple[str, str, str]]) -> InlineKeyboardMarkup:
    """
    Top-level /calculators menu. calculators: list of (calc_id, title, emoji)
    tuples, 2 buttons per row, in whatever order the caller passes.
    """
    rows = []
    row = []
    for calc_id, title, emoji in calculators:
        row.append(InlineKeyboardButton(text=f"{emoji} {title}", callback_data=f"cf:start:{calc_id}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def calc_cancel_kb() -> InlineKeyboardMarkup:
    """Cancel button shown alongside a calculator's plain-text number-entry prompts."""
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Cancel", callback_data="cf:cancel")]])


def interaction_menu_kb(drug_count: int) -> InlineKeyboardMarkup:
    """
    Buttons shown alongside the interaction checker's free-text 'type a drug
    name to add it' prompt. 'Check interactions' only appears once there are
    at least 2 drugs (nothing to cross-check with just 1).
    """
    rows = []
    if drug_count > 0:
        rows.append([InlineKeyboardButton(text="🗑 Remove last", callback_data="ix:remove_last")])
    if drug_count >= 2:
        rows.append([InlineKeyboardButton(text="✅ Check Interactions", callback_data="ix:check")])
    rows.append([InlineKeyboardButton(text="❌ Cancel", callback_data="ix:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def cancel_kb() -> InlineKeyboardMarkup:
    """
    The ❌ Cancel button attached to any prompt that waits for the user to
    type something.

    Replaces telling people to type "/cancel" in the message text: a
    button is one tap, is discoverable without reading, and translates
    with the rest of the UI. The /cancel COMMAND still works everywhere it
    did -- it's just no longer the only way out, or something the user has
    to be told about. bot.py's ui:cancel handler is what this taps into.
    """
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Cancel", callback_data="ui:cancel")]])


def drug_suggestion_kb(options: list[tuple[str, str]], prefix: str) -> InlineKeyboardMarkup:
    """
    "Did you mean...?" for any flow where a typed drug name didn't match the
    FDA database and name_resolver.resolve_drug_names() found candidates that
    DO resolve -- a misspelling, a brand name, or a name written in the
    user's own language.

    options: [(cache_id, display_name)] -- the cache_id references the label
    already fetched while verifying that candidate, so confirming doesn't
    cost a second openFDA round-trip.
    prefix: callback namespace of the calling flow ("dqa:pick" for 💊 Ask
    About Drugs, "dose:pick" for /dose), so the same keyboard lands the user
    back in whichever flow they were in.

    One button per candidate rather than a yes/no, since the whole point is
    to let the user pick when a mangled or transliterated name is ambiguous
    between real drugs. "None of these" is always offered so an AI guess is
    never the only way forward.
    """
    rows = [
        [InlineKeyboardButton(text=f"💊 {name}", callback_data=f"{prefix}:{cache_id}")]
        for cache_id, name in options
    ]
    rows.append([InlineKeyboardButton(text="❌ None of these", callback_data=f"{prefix}:none")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def interaction_confirm_kb() -> InlineKeyboardMarkup:
    """
    Shown when a typed drug name didn't match the FDA database directly but
    interaction_ai.resolve_drug_name() found a likely candidate (a typo fix
    or a brand->generic resolution) -- the user confirms before it's added,
    rather than it being added silently on an AI guess.
    """
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Yes, that's it", callback_data="ix:confirm:yes"),
                InlineKeyboardButton(text="❌ No", callback_data="ix:confirm:no"),
            ]
        ]
    )


def chapter_ai_kb(cache_id: str) -> InlineKeyboardMarkup:
    """Buttons attached to a just-sent chapter PDF: on-demand AI summary / self-test quiz / mnemonics for that chapter."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📝 Summarize", callback_data=f"chai:sum:{cache_id}"),
                InlineKeyboardButton(text="❓ Quiz me", callback_data=f"chai:quiz:{cache_id}"),
            ],
            [InlineKeyboardButton(text="🧠 Mnemonics", callback_data=f"chai:mnem:{cache_id}")],
        ]
    )


def calc_choice_kb(field_index: int, options: list[tuple[str, object]]) -> InlineKeyboardMarkup:
    """
    Buttons for a calculator's choice/yes-no field. options: list of
    (label, value) tuples -- the value itself never goes in callback_data
    (only its index does), so it can be any type (bool, str, etc.).
    field_index is included so a stale tap from an earlier step (or an
    earlier calculator run) can be detected and rejected.
    """
    rows = [
        [InlineKeyboardButton(text=label, callback_data=f"cf:ans:{field_index}:{i}")]
        for i, (label, _value) in enumerate(options)
    ]
    rows.append([InlineKeyboardButton(text="❌ Cancel", callback_data="cf:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def make_searchable_kb(pending_id: str) -> InlineKeyboardMarkup:
    """Shown after chapter-splitting finishes, offering to index the whole book for Q&A ('Ask my book')."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔍 Make this book searchable (Ask AI)", callback_data=f"index:{pending_id}")]
        ]
    )


def book_picker_kb(books: dict, multi_url: str | None = None) -> InlineKeyboardMarkup:
    """
    One button per indexed book. books: {book_id: {"title": ..., "num_chunks": ...}}
    multi_url, when given, adds a button that opens the mini app's 💬 Ask
    tab, where several books and the specialty libraries can be ticked and
    asked together.
    """
    rows = [
        [InlineKeyboardButton(text=f"📖 {info['title']}", callback_data=f"askbook:{book_id}")]
        for book_id, info in books.items()
    ]
    if multi_url:
        rows.append(
            [InlineKeyboardButton(text="☑️ Ask several books / specialty books", web_app=WebAppInfo(url=multi_url))]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def drug_search_inline_kb(bot_username: str) -> InlineKeyboardMarkup:
    """
    A button that, when tapped, switches the chat's text input into inline
    mode pre-filled with '@yourbot '. Typing after that triggers Telegram's
    live inline-query suggestions (see bot.py's inline_query handler).
    """
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔍 Start typing a drug name...",
                    switch_inline_query_current_chat="",
                )
            ]
        ]
    )


# ---------------------------------------------------------------------------
# Drugs Info (drug interactions, drug lookup)
# ---------------------------------------------------------------------------

def drugs_info_kb(language: str | None = None) -> InlineKeyboardMarkup:
    """
    The two drug tools, which is all this menu is.

    It replaces the old "Clinical Tools" submenu, which had grown into a
    drawer of six unrelated things: ECG and lab interpretation, the
    calculators, and three separate drug entries -- "Ask About Drugs",
    "Drug Interactions" and "Drug Lookup". Three doors onto drug
    information is two too many, and the distinction between asking about a
    drug and looking one up was never visible from the labels. They are now
    one door with two tabs: compare drugs, or ask about one.

    The calculators moved out to the top level (BTN_CALCULATORS), and ECG
    and lab interpretation were retired, so nothing is left that "Clinical
    Tools" was the heading for.

    Inline buttons are matched by callback_data, not by their caption, so
    translating these is safe with no filter changes -- unlike the reply
    keyboard above, where the caption IS the routing key (see ButtonText).
    """
    items = [
        ("🔀 Drug Interactions", "clin:interactions"),
        ("💊 Drug LookUp", "study:drugqa"),
    ]
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=ui_text.t(language, label), callback_data=cb)] for label, cb in items]
    )


# ---------------------------------------------------------------------------
# Study Tools (flashcards, PDF splitter, notes, Ask My Books, bookmarks)
# ---------------------------------------------------------------------------

def study_tools_kb(language: str | None = None) -> InlineKeyboardMarkup:
    items = [
        ("🗂 Flashcards", "study:flashcards"),
        ("✂️ PDF Splitter", "study:pdfsplit"),
        ("📓 My Notes", "study:notes"),
        ("💬 Ask My Books", "study:askbooks"),
        ("🔖 Bookmarks", "study:bookmarks"),
    ]
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=ui_text.t(language, label), callback_data=cb)] for label, cb in items]
    )


# ---------------------------------------------------------------------------
# Customer "My Plan" panel
# ---------------------------------------------------------------------------

def checkout_url() -> str:
    """This site's checkout page (site/checkout.html), opened as a Mini App; "" when the app has no address."""
    from urllib.parse import urlsplit
    from config import WEBAPP_URL
    u = urlsplit(WEBAPP_URL or "")
    return f"https://{u.netloc}/checkout" if u.scheme == "https" and u.netloc else ""


def sales_bot_kb(username: str, name: str) -> InlineKeyboardMarkup:
    """One button that opens the sales bot, where a requested book is bought."""
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=f"🛒 Buy or upgrade -- {name}", url=f"https://t.me/{username}")
    ]])


def my_plan_kb(sales_username: str, sales_name: str) -> InlineKeyboardMarkup:
    """Buying a plan: the checkout inside this bot (owner, 23 Dec 2026: the same as the website's), or the sales bot."""
    rows = []
    if checkout_url():
        rows.append([InlineKeyboardButton(text="🛒 Buy or upgrade", web_app=WebAppInfo(url=checkout_url()))])
    rows.append([InlineKeyboardButton(text=f"{'Or buy in' if rows else '🛒 Buy or upgrade --'} {sales_name}",
                                      url=f"https://t.me/{sales_username}")])
    # Language deliberately absent: it moved out to BTN_LANGUAGE on the main
    # menu. customer_flow still handles the old "plan:language" callback, so
    # the button in any My Plan message already sitting in a user's chat
    # history keeps working instead of going silently dead.
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ---------------------------------------------------------------------------
# Admin panel
# ---------------------------------------------------------------------------

def admin_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📊 Stats", callback_data="admin:stats")],
            [InlineKeyboardButton(text="💳 Subscriptions", callback_data="admin:subs")],
            [InlineKeyboardButton(text="💰 Cost dashboard", callback_data="admin:cost")],
            [InlineKeyboardButton(text="📢 Broadcast", callback_data="admin:broadcast")],
            [InlineKeyboardButton(text="🧪 Test functionality", callback_data="admin:test")],
            [InlineKeyboardButton(text="🪵 Recent errors", callback_data="admin:errors")],
            [InlineKeyboardButton(text="🐞 Reported problems", callback_data="admin:reports")],
            [InlineKeyboardButton(text="📚 Book Requests", callback_data="admin:bookrequests")],
            [InlineKeyboardButton(text="🏥 Specialty libraries", callback_data="admin:shlib")],
        ]
    )


def specialty_key(name: str) -> str:
    """A short, stable id for a specialty in callback_data (names can be long or non-Latin; the limit is 64 bytes)."""
    import hashlib

    return hashlib.sha1(name.lower().encode()).hexdigest()[:10]


def admin_specialties_kb(catalog: list[dict]) -> InlineKeyboardMarkup:
    """One button per specialty (with its book count), plus "New specialty"."""
    buttons = [
        InlineKeyboardButton(text=f"{s['name']} ({len(s['books'])})", callback_data=f"admin:shspec:{specialty_key(s['name'])}")
        for s in catalog
    ]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]  # every specialty is listed: two per row
    rows.append([InlineKeyboardButton(text="➕ New specialty", callback_data="admin:shnew")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def book_request_offer_kb(request_id: str, price_usd: float) -> InlineKeyboardMarkup:
    """Sent to the CUSTOMER once an admin quotes a price via /pricebook -- see book_requests.py's pending -> quoted -> paid -> delivered flow."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"✅ Accept (${price_usd:.2f}) -- buy in the sales bot", callback_data=f"bookreq:accept:{request_id}")],
            [InlineKeyboardButton(text="❌ Decline", callback_data=f"bookreq:decline:{request_id}")],
        ]
    )


def admin_lookup_result_kb(target_id: int, blocked: bool) -> InlineKeyboardMarkup:
    from config import CREDIT_PACKS, TIER_ORDER, TIERS

    rows = [
        [InlineKeyboardButton(text=f"Plan: {TIERS[t]['label']}", callback_data=f"admin:tier:{target_id}:{t}") for t in TIER_ORDER],
        [InlineKeyboardButton(text=f"+{p['credits']} credits", callback_data=f"admin:credits:{target_id}:{p['credits']}")
         for p in CREDIT_PACKS],
        [
            InlineKeyboardButton(text="+7d", callback_data=f"admin:grant:{target_id}:7"),
            InlineKeyboardButton(text="+30d", callback_data=f"admin:grant:{target_id}:30"),
            InlineKeyboardButton(text="+90d", callback_data=f"admin:grant:{target_id}:90"),
        ],
        [InlineKeyboardButton(text="✏️ Custom amount", callback_data=f"admin:grantcustom:{target_id}")],
        [InlineKeyboardButton(text="🚫 Revoke premium", callback_data=f"admin:revoke:{target_id}")],
    ]
    if blocked:
        rows.append([InlineKeyboardButton(text="✅ Unblock", callback_data=f"admin:block:{target_id}:off")])
    else:
        rows.append([InlineKeyboardButton(text="🚫 Block", callback_data=f"admin:block:{target_id}:on")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ---------------------------------------------------------------------------
# Flashcards
# ---------------------------------------------------------------------------

def flashcard_book_picker_kb(books: dict) -> InlineKeyboardMarkup:
    """books: {book_id: {"title": ...}}"""
    rows = [
        [InlineKeyboardButton(text=f"📖 {info['title']}", callback_data=f"flash:book:{book_id}")]
        for book_id, info in books.items()
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def flashcard_book_menu_kb(
    book_id: str, due_count: int, all_count: int, hard_count: int, has_deck: bool, has_multiple_chapters: bool
) -> InlineKeyboardMarkup:
    rows = []
    if due_count:
        rows.append([InlineKeyboardButton(text=f"🔁 Review due ({due_count})", callback_data=f"flash:review:{book_id}:due:all")])
    if all_count:
        rows.append([InlineKeyboardButton(text=f"📚 Review all ({all_count})", callback_data=f"flash:review:{book_id}:all:all")])
    if hard_count:
        rows.append([InlineKeyboardButton(text=f"❗ Review hard ({hard_count})", callback_data=f"flash:review:{book_id}:hard:all")])
    if has_multiple_chapters:
        rows.append([InlineKeyboardButton(text="📂 Filter by chapter", callback_data=f"flash:chapfilter:{book_id}")])
    rows.append([InlineKeyboardButton(text="➕ Generate cards from chapters", callback_data=f"flash:genpick:{book_id}")])
    if has_deck:
        rows.append([InlineKeyboardButton(text="📤 Export to Anki (.apkg)", callback_data=f"flash:export:{book_id}")])
        rows.append([InlineKeyboardButton(text="🗑 Delete this deck", callback_data=f"flash:delete:{book_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def flashcard_chapter_filter_kb(book_id: str, chapter_counts: dict) -> InlineKeyboardMarkup:
    """
    chapter_counts: {chapter_index: (title, card_count)} for every chapter
    that has at least one card -- picking one scopes the next due/all/hard
    review-mode choice (flashcard_review_mode_kb) to just that chapter.
    """
    rows = [
        [InlineKeyboardButton(text=f"{title[:45]} ({count})", callback_data=f"flash:chapfilterpick:{book_id}:{idx}")]
        for idx, (title, count) in sorted(chapter_counts.items())
    ]
    rows.append([InlineKeyboardButton(text="⬅️ Back", callback_data=f"flash:book:{book_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def flashcard_review_mode_kb(book_id: str, chapter_index, due_count: int, all_count: int, hard_count: int) -> InlineKeyboardMarkup:
    """Same due/all/hard choice as flashcard_book_menu_kb's top rows, scoped to one chapter (chapter_index) instead of the whole deck."""
    rows = []
    if due_count:
        rows.append([InlineKeyboardButton(text=f"🔁 Due ({due_count})", callback_data=f"flash:review:{book_id}:due:{chapter_index}")])
    if all_count:
        rows.append([InlineKeyboardButton(text=f"📚 All ({all_count})", callback_data=f"flash:review:{book_id}:all:{chapter_index}")])
    if hard_count:
        rows.append([InlineKeyboardButton(text=f"❗ Hard ({hard_count})", callback_data=f"flash:review:{book_id}:hard:{chapter_index}")])
    rows.append([InlineKeyboardButton(text="⬅️ Back", callback_data=f"flash:chapfilter:{book_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def flashcard_chapter_multiselect_kb(book_id: str, chapters: list[dict], selected: set) -> InlineKeyboardMarkup:
    """
    Toggle-checkbox chapter picker for flashcard generation -- unlike the
    old single-chapter flash:gen: picker this replaced, any number of
    chapters can be selected before continuing. Re-sent via
    edit_reply_markup on every toggle so the ✅/⬜ marks update in place
    instead of spamming a new message per tap.
    """
    rows = [
        [
            InlineKeyboardButton(
                text=f"{'✅' if i in selected else '⬜'} {ch['title'][:55]}",
                callback_data=f"flash:chtoggle:{book_id}:{i}",
            )
        ]
        for i, ch in enumerate(chapters)
    ]
    if selected:
        rows.append([InlineKeyboardButton(text=f"▶️ Continue ({len(selected)} selected)", callback_data=f"flash:chdone:{book_id}")])
    rows.append([InlineKeyboardButton(text="❌ Cancel", callback_data=f"flash:chcancel:{book_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def flashcard_count_kb(book_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="10", callback_data=f"flash:count:{book_id}:10"),
                InlineKeyboardButton(text="20", callback_data=f"flash:count:{book_id}:20"),
                InlineKeyboardButton(text="30", callback_data=f"flash:count:{book_id}:30"),
                InlineKeyboardButton(text="50", callback_data=f"flash:count:{book_id}:50"),
            ],
            [InlineKeyboardButton(text="✏️ Custom amount", callback_data=f"flash:countcustom:{book_id}")],
        ]
    )


def flashcard_reveal_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔎 Show answer", callback_data="flash:reveal")]])


def flashcard_rate_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="❌ Again", callback_data="flash:rate:0"),
                InlineKeyboardButton(text="😕 Hard", callback_data="flash:rate:3"),
                InlineKeyboardButton(text="🙂 Good", callback_data="flash:rate:4"),
                InlineKeyboardButton(text="😎 Easy", callback_data="flash:rate:5"),
            ]
        ]
    )


def admin_test_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📝 Chapter summary", callback_data="admin:testrun:summary")],
            [InlineKeyboardButton(text="❓ Chapter quiz", callback_data="admin:testrun:quiz")],
            [InlineKeyboardButton(text="🧠 Mnemonics", callback_data="admin:testrun:mnemonics")],
            [InlineKeyboardButton(text="🔑 Check API keys", callback_data="admin:testrun:keys")],
        ]
    )
