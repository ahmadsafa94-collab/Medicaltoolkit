import os
from dotenv import load_dotenv

load_dotenv()

TELEGRAM_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
ANTHROPIC_API_KEY = os.environ["ANTHROPIC_API_KEY"]
# Only needed for an Anthropic API key that is NOT scoped to a workspace
# (Anthropic then requires the workspace on every request). The ID is shown
# in the Anthropic Console under Settings -> Workspaces. Leave unset for a
# normal workspace-scoped key.
ANTHROPIC_WORKSPACE_ID = os.environ.get("ANTHROPIC_WORKSPACE_ID", "").strip()
VOYAGE_API_KEY = os.environ["VOYAGE_API_KEY"]
# Optional but strongly recommended in production: without a key openFDA
# allows 1,000 requests/day per server IP (each drug lookup can use up to
# 3), with one it allows 120,000. Free at https://open.fda.gov/apis/authentication/
OPENFDA_API_KEY = os.environ.get("OPENFDA_API_KEY", "").strip()

# Public HTTPS URL the Book Shelf mini app is served from, e.g.
# "https://yourapp.herokuapp.com/webapp/" -- this is what gets registered
# with @BotFather as the bot's Menu Button / Mini App URL, and what the
# 📚 Book Shelf keyboard button opens. Telegram REQUIRES this to be a real
# HTTPS URL; it will not open a plain http:// or localhost address.
WEBAPP_URL = os.environ.get("WEBAPP_URL", "")


def web_origins() -> list[str]:
    """
    Every address the app is opened from: WEBAPP_URL's, Railway's own
    domain (old Telegram links and buttons still point there), and any in
    EXTRA_WEB_ORIGINS (comma-separated, e.g. "https://www.medicaltoolkit.app").
    The book bucket accepts direct uploads from all of them.
    """
    from urllib.parse import urlsplit

    out = []
    if WEBAPP_URL:
        u = urlsplit(WEBAPP_URL)
        out.append(f"{u.scheme}://{u.netloc}")
    railway = os.environ.get("RAILWAY_PUBLIC_DOMAIN", "").strip()
    if railway:
        out.append(f"https://{railway}")
    out += [o.strip().rstrip("/") for o in os.environ.get("EXTRA_WEB_ORIGINS", "").split(",") if o.strip()]
    return list(dict.fromkeys(out))

# Port the merged bot+webapp process listens on. Hosting platforms that
# assign a dynamic port (Heroku, Render, etc.) set $PORT themselves.
PORT = int(os.environ.get("PORT", 8000))

# Where EVERYTHING this bot persists lives, per user -- uploaded PDFs/split
# chapters, subscriptions.py's plan/usage/trial data, library.py's book
# registry, admin_log.py's error/report logs, cost_ledger.py's spend log,
# notes.py, flashcards.py, user_history.py, and (via QA_INDEX_DIR below,
# which defaults UNDER this same directory) the "Ask my book" search indexes.
#
# IMPORTANT: on a host with an ephemeral filesystem (Railway, Heroku, most
# container platforms), the default "./storage" is wiped on every redeploy
# -- restart, new build, even just a config-var change can trigger one.
# To keep data across deploys, set STORAGE_DIR to a path backed by a
# persistent volume (e.g. Railway: Add a Volume to this service, mount it
# at /data, then set STORAGE_DIR=/data as an environment variable) BEFORE
# real users start accumulating data there.
STORAGE_DIR = os.environ.get("STORAGE_DIR", "./storage")

# Claude model to use for chapter-boundary detection and Q&A answers
CLAUDE_MODEL = "claude-sonnet-5"

# Model for translating UI labels and bot messages (see ui_text.py). A
# deliberately smaller, faster model: these are short fixed strings, and
# the call sits directly in the send path, so its latency is added to
# every message a non-English user receives until it's cached. Using the
# main model here made the bot noticeably slower in other languages for
# no gain in quality on a handful of button captions.
TRANSLATION_MODEL = "claude-haiku-4-5-20251001"

# Embedding model for "Ask my book" semantic search. voyage-context-4
# embeds each passage together with the text around it (pdf_qa sends a book
# in sections), so a passage like "the usual dose is 300 mg twice daily"
# still knows which drug it is about. Chosen over voyage-4-large on
# 2026-11-21: same price ($0.12/M tokens), better fit for textbook prose.
# Changing this makes every existing index stale: books then show as "not
# searchable" again and must be re-indexed (see library.index_is_current).
VOYAGE_MODEL = "voyage-context-4"

# Second-stage ranking: the search pulls a wide set of candidate passages,
# then this reranker reads the question against each one and keeps the
# best. ~10k tokens per question at $0.05/M, i.e. ~$0.0005.
VOYAGE_RERANK_MODEL = "rerank-2.5"
QA_RERANK_CANDIDATES = 30        # candidates handed to the reranker for one book
QA_MULTI_RERANK_CANDIDATES = 60  # ...and across all books of a multi-book question

# Chapter detection reads a book in windows of this many pages, one AI
# call per window (see pdf_processor.detect_chapters). It used to be a hard
# cap on the whole book; long textbooks are now simply read in several
# windows.
MAX_PAGES_PER_PASS = 1000

# The largest book accepted anywhere (chat upload, Book Shelf upload,
# chapter division). What grows with page count is processing TIME -- text
# extraction is local CPU work at roughly a second per few pages -- so the
# timeouts below scale with the book's length (scaled_timeout) rather than
# cutting a long book off. Override with the MAX_BOOK_PAGES env var.
MAX_BOOK_PAGES = int(os.environ.get("MAX_BOOK_PAGES", "20000"))


def scaled_timeout(base_seconds: int, page_count: int) -> int:
    """`base_seconds` is the budget per 1,000 pages; a 3,200-page book gets four times it."""
    return base_seconds * max(1, -(-int(page_count) // 1000))

# Telegram's Bot API hard-caps file downloads at 20MB for regular bots --
# there is no way to download a bigger file via bot.get_file(), so we check
# this BEFORE attempting a download and tell the user clearly, rather than
# letting the download fail deep inside aiogram with no user-facing message.
MAX_UPLOAD_BYTES = 20 * 1024 * 1024

# Hard ceiling on the whole "extract pages + ask Claude for chapter
# boundaries" pipeline. Without this, a slow/complex PDF (extraction is
# local CPU work with no natural timeout of its own) or a stalled network
# call could leave the user staring at "Reading pages..." indefinitely with
# no feedback and no way to know whether it's still working. Past this many
# seconds, the upload fails with a clear message instead of hanging silently.
PDF_PROCESSING_TIMEOUT_SECONDS = 750

# Anthropic/Voyage API client timeouts (seconds). Anthropic's SDK default is
# already ~10 minutes, which is far too long to sit silently for a Telegram
# bot -- set an explicit, shorter bound so a stalled request fails fast
# enough for PDF_PROCESSING_TIMEOUT_SECONDS above to actually be meaningful.
ANTHROPIC_CLIENT_TIMEOUT_SECONDS = 120
# Voyage's client has NO default timeout at all (confirmed against Voyage's
# own docs) and no retries by default -- both matter here since indexing a
# long book makes many sequential embedding calls.
VOYAGE_CLIENT_TIMEOUT_SECONDS = 60
VOYAGE_CLIENT_MAX_RETRIES = 2

# "Ask my book" (RAG) settings. Defaults UNDER STORAGE_DIR (not an
# independent "./storage/qa_indexes" literal) so that setting/mounting a
# volume at STORAGE_DIR alone is enough to persist everything -- indexes
# included -- across a redeploy; override separately only if you actually
# want them on different storage.
QA_INDEX_DIR = os.environ.get("QA_INDEX_DIR", os.path.join(STORAGE_DIR, "qa_indexes"))
QA_CHUNK_SIZE_CHARS = 1200      # ~250-300 tokens per chunk
QA_CHUNK_OVERLAP_CHARS = 100    # small: contextual embeddings already carry the neighbouring text; this only keeps a split sentence whole for the answer
QA_TOP_K = 6                    # how many chunks to feed Claude per question
QA_EMBED_BATCH_SIZE = 100       # texts per Voyage API call (Voyage's own cap is 1000/request)
# Overall cap on the indexing pipeline (extract -> chunk -> embed -> save).
# Embedding is many sequential network calls for a long book, so this is
# intentionally more generous than PDF_PROCESSING_TIMEOUT_SECONDS.
QA_INDEXING_TIMEOUT_SECONDS = 600

# --- Book Shelf mini app settings ---

# The mini app's own upload limit is deliberately larger than the chat's
# MAX_UPLOAD_BYTES (Telegram's Bot API hard-caps a bot's file downloads at
# 20MB -- see MAX_UPLOAD_BYTES above). The mini app's uploader posts the
# file straight from the browser to OUR OWN server over plain HTTPS, never
# through Telegram's Bot API at all, so that 20MB ceiling simply doesn't
# apply there. Raised from 200MB/1,500 pages at the owner's request so full
# reference textbooks fit; override with MAX_SHELF_UPLOAD_MB. Mind the
# storage volume: every book kept on a shelf counts against it.
MAX_SHELF_UPLOAD_BYTES = int(os.environ.get("MAX_SHELF_UPLOAD_MB", "800")) * 1024 * 1024
MAX_SHELF_UPLOAD_PAGES = MAX_BOOK_PAGES

# Background-job timeouts for the mini app's longer-running actions,
# following the same "never let the user stare at a spinner forever"
# principle as PDF_PROCESSING_TIMEOUT_SECONDS/QA_INDEXING_TIMEOUT_SECONDS.
CHAPTER_DIVISION_TIMEOUT_SECONDS = 750
# Whole-book summaries now map-reduce EACH chapter that's long enough to need
# it (see chapter_ai.summarize_chapter_full), not just make one call per
# chapter -- raised from 900 to give a book with several long chapters
# enough room to actually finish instead of timing out partway through.
BOOK_SUMMARY_TIMEOUT_SECONDS = 1500
# Raised from 120: a single chapter's summary can now be several sequential
# Claude calls (map-reduce) for a long chapter instead of always being one
# call, since it covers the WHOLE chapter rather than truncating it.
CHAPTER_SUMMARY_TIMEOUT_SECONDS = 300
QUIZ_GENERATION_TIMEOUT_SECONDS = 180
FLASHCARD_GENERATION_TIMEOUT_SECONDS = 120
ASK_TIMEOUT_SECONDS = 30
# "Send chapter files to my chat" from the Book Shelf mini app: splits the
# book into one PDF per chapter and sends each as a Telegram document, same
# work bot.py's chat-upload flow does synchronously -- generous since it
# scales with chapter count and each document send has its own network cost.
SEND_CHAPTER_FILES_TIMEOUT_SECONDS = 300


# --- Admin / premium subscription system ---

# Telegram numeric user IDs (not usernames -- Telegram doesn't hand a bot a
# stable username, only a numeric id) allowed into the admin panel. Comma-
# separated in the env var, e.g. "111111111,222222222". A user's numeric id
# is shown to them by @userinfobot, or appears in this bot's own /whoami.
ADMIN_USER_IDS = {
    int(x) for x in os.environ.get("ADMIN_USER_IDS", "").replace(" ", "").split(",") if x
}

# Public @username (no leading "@") of the admin who should receive 🆘
# Support taps. When set, bot.py's btn_support sends a real https://t.me/
# link so the user lands in a genuine, direct Telegram chat with that admin
# -- not one relayed through this bot. When unset (the default), Support
# falls back to the same live-forward-to-every-admin prompt Report a
# problem uses (customer_flow.py's _prompt_support), since there's no
# username to link to.
SUPPORT_ADMIN_USERNAME = os.environ.get("SUPPORT_ADMIN_USERNAME", "").lstrip("@").strip()

# Free-tier DAILY caps on the AI-heavy features -- see subscriptions.py.
# A request that fails is refunded, so these count only answers delivered.
# Dose lookup, calculators and the glossary stay free and uncapped since
# they don't call Claude. Drug interactions DO (one call over every drug's
# label) and share the "questions" allowance in both chat and the mini app.
# All three are per UTC DAY, not per month. A monthly bucket gets drained
# in a single study session and then locks a free user out for weeks, which
# makes the free tier feel broken rather than limited; a daily allowance
# refills every morning, so it stays useful while still being a steady,
# visible nudge toward Premium.
#
# These are now the GUEST limits: anyone not logged in to an account (see
# accounts.py), not Premium and not the admin. A guest gets a small daily
# taste of the AI and no uploads; logging in gives full access.
FREE_DAILY_SUMMARIES = 0
FREE_DAILY_QUIZZES = 0
FREE_DAILY_QUESTIONS = 3
# Flashcard generation used to draw from the summaries allowance, which
# confused users ("why did making cards use up a summary?").
FREE_DAILY_FLASHCARD_SETS = 0
# Uploading a PDF (or re-dividing one) runs an AI chapter split over up to
# 1,000 pages -- the single most expensive thing a free user can trigger,
# and repeatable by deleting and re-uploading. (Indexing for "Ask my book"
# is not metered: Voyage embeddings cost cents even for a 1,000-page book.)
FREE_DAILY_BOOK_PROCESSING = 0

# How many books a FREE user may keep on their 📚 Book Shelf at once. Unlike
# the monthly caps above this is a standing limit on stored books, not a
# per-month allowance: it counts what's on the shelf right now, so deleting
# a book immediately frees the slot. Premium is unlimited. Existing shelves
# already over the limit are never touched -- the check only blocks ADDING
# a book, so nobody loses a book they already uploaded.
FREE_SHELF_BOOKS = 0  # guests can't upload (books already on a shelf stay)

# Telegram Stars pricing (currency code "XTR" in sendInvoice), in the order
# the plans are offered in ⭐ My Plan. 1 Star was roughly $0.016 to purchase
# as of Sept 2026, so these land near $5.60 / $12 / $24 / $40.
#
# "payload" is what Telegram echoes back to us on successful_payment, and it
# is the ONLY thing that tells us how many days to grant -- so once a plan
# has been sold under a payload, that string must never change or be reused
# for a different duration. The 1-month and 1-year payloads deliberately
# keep their original "premium_month"/"premium_year" spelling from when
# those were the only two plans: an invoice opened before a deploy can be
# paid after it, and a renamed payload would land such a payment in
# handle_successful_payment's "unrecognized" branch -- charging the user
# and granting them nothing.
PREMIUM_PLANS = [
    {"payload": "premium_month", "label": "1 month", "days": 30, "stars": 350},
    {"payload": "premium_3month", "label": "3 months", "days": 90, "stars": 750},
    {"payload": "premium_6month", "label": "6 months", "days": 180, "stars": 1500},
    {"payload": "premium_year", "label": "1 year", "days": 365, "stars": 2500},
]

# Same $0.016/Star rate as above (1 / 0.016 = 62.5), used by book_requests.py
# to convert an admin's USD quote for a 📚 Requested Book into a Stars
# invoice amount -- the one other place in the bot where a price is set ad
# hoc in dollars rather than being one of the two fixed Premium prices.
USD_TO_STARS_RATE = 62.5

# Both sides of a referral get this many bonus days of Premium once the
# REFERRED user completes their first successful Stars payment.
REFERRAL_BONUS_DAYS = 30

# Claude/Voyage per-million-token USD prices, used only to estimate spend
# for the admin cost dashboard (cost_ledger.py) -- NOT sent to either API.
# Update these if Anthropic/Voyage change their published rates.
CLAUDE_INPUT_PRICE_PER_MILLION_USD = 2.0
CLAUDE_OUTPUT_PRICE_PER_MILLION_USD = 10.0
VOYAGE_PRICE_PER_MILLION_USD = 0.12         # voyage-context-4
VOYAGE_RERANK_PRICE_PER_MILLION_USD = 0.05  # rerank-2.5

# How many of the most recent server-side exceptions the admin panel's
# "Recent errors" view keeps around (see bot.py's global_error_handler).
MAX_RECENT_ERRORS = 50

# How many of the most recent 🐞 Report a problem submissions the admin
# panel's "Reported problems" view keeps around (see admin_log.py).
MAX_RECENT_REPORTS = 100


# --- Lexicomp / Lexidrug via a VMOS Cloud phone -------------------------
# The 📘 Lexicomp tab reads monographs off the Lexidrug app installed on a
# VMOS Cloud phone (see lexidrug.py / vmos_client.py). Keys come from the
# VMOS console: Developer -> API. The pad code is the phone's instance id
# (e.g. AC32010601132). Leave the keys blank and the tab says it's offline.
VMOS_ACCESS_KEY = os.environ.get("VMOS_ACCESS_KEY", "").strip()
VMOS_SECRET_KEY = os.environ.get("VMOS_SECRET_KEY", "").strip()
VMOS_PAD_CODE = os.environ.get("VMOS_PAD_CODE", "").strip()
VMOS_API_BASE = os.environ.get("VMOS_API_BASE", "https://api.vmoscloud.com").strip()
VMOS_CMD_MODE = os.environ.get("VMOS_CMD_MODE", "auto").strip().lower()  # auto | sync | async

# Android package of the Lexidrug app on the phone. Find it with /lexitest
# packages (lists installed packages matching "lexi").
LEXIDRUG_PACKAGE = os.environ.get("LEXIDRUG_PACKAGE", "com.lexi.android.core").strip()
# Optional resource-id (or its suffix, e.g. "search_src_text") of the app's
# search box. Blank = use the first text field / "Search" element on screen.
LEXIDRUG_SEARCH_ID = os.environ.get("LEXIDRUG_SEARCH_ID", "").strip()
LEXIDRUG_LAUNCH_WAIT_SECONDS = float(os.environ.get("LEXIDRUG_LAUNCH_WAIT_SECONDS", "4"))
LEXIDRUG_RESULT_WAIT_SECONDS = float(os.environ.get("LEXIDRUG_RESULT_WAIT_SECONDS", "2.5"))
LEXIDRUG_MAX_SCROLLS = int(os.environ.get("LEXIDRUG_MAX_SCROLLS", "30"))
LEXIDRUG_CACHE_TTL_SECONDS = int(os.environ.get("LEXIDRUG_CACHE_TTL_DAYS", "14")) * 86400
