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
# Small fixed jobs where a trial (Dec 2026) found Claude Haiku 5.5 equal to the
# main model: a question rewritten into English for book search, the
# medical-book check on upload, and search-box queries for websites. Drug-name
# matching and interface translations were NOT equal and stay where they are.
SMALL_JOB_MODEL = os.environ.get("SMALL_JOB_MODEL", "claude-haiku-5-5")

# Drug LookUp answers (written from one drug's monograph). A trial (Dec
# 2026, /drugqatrial) found Haiku 5.5 as accurate as Sonnet 5 on 21 questions,
# a little less thorough on a few, at 1/20th the cost and half the time.
# The Railway variable DRUG_QA_MODEL overrides it.
DRUG_QA_MODEL = os.environ.get("DRUG_QA_MODEL", "claude-haiku-5-5")

# Grades the trainee's diagnosis and plan at the end of a patient case. The
# case trial (/casetrial) found Haiku's feedback as good as Sonnet's at about
# 1/17 of the cost. The Railway variable CASE_FEEDBACK_MODEL overrides it.
CASE_FEEDBACK_MODEL = os.environ.get("CASE_FEEDBACK_MODEL", "claude-haiku-5-5")

# Features the model trial (/modeltrial, Dec 2026) found Haiku 5.5 equal to the
# main model on, at about 1/20 of the cost. Each has a Railway variable to put
# it back. Stayed on CLAUDE_MODEL because Haiku was worse: chapter detection
# (skipped whole runs of chapters), patient-case writing (half failed),
# mnemonics (letters that didn't map), flashcards (one failed reply),
# interaction checks and dose review (severity errors).
ASK_MODEL = os.environ.get("ASK_MODEL", "claude-haiku-5-5")            # Ask your books (one or several)
EXPLAIN_MODEL = os.environ.get("EXPLAIN_MODEL", "claude-haiku-5-5")    # reader: explain a passage
SUMMARY_MODEL = os.environ.get("SUMMARY_MODEL", "claude-haiku-5-5")    # chapter and page-range summaries
QUIZ_MODEL = os.environ.get("QUIZ_MODEL", "claude-haiku-5-5")          # multiple-choice quizzes
# Checks a PDF's own chapter bookmarks against its pages (front matter, part
# headings, bookmarks that point at the wrong page). Books without usable
# bookmarks still go to CLAUDE_MODEL for full chapter detection.
CHAPTER_CHECK_MODEL = os.environ.get("CHAPTER_CHECK_MODEL", "claude-haiku-5-5")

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
# Answers from books the thorough way (book_answer.py): a wider search, the question's own words as well as its meaning,
# the text around each passage, and a second search before "not found". Off: the quick way in pdf_qa.py.
# On since 25 Dec 2026 (owner): on 75 questions with 441 known facts it found 88% (75% / 80% before) for $0.0021 a
# question instead of $0.0009. ASK_THOROUGH=0 brings the earlier way back.
ASK_THOROUGH = os.environ.get("ASK_THOROUGH", "1") == "1"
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
# The longest book "Summarize whole book" takes (owner, 31 Dec 2026). It reads every page, so a textbook of thousands of
# pages used a large part of a month's credits and usually ran out of time (above) before it finished; longer books are
# summarized a chapter or a page range at a time. Shown in the app too: MAX_BOOK_SUMMARY_PAGES in webapp/app.js.
MAX_BOOK_SUMMARY_PAGES = 200
QUIZ_GENERATION_TIMEOUT_SECONDS = 180
FLASHCARD_GENERATION_TIMEOUT_SECONDS = 120
ASK_TIMEOUT_SECONDS = 60  # a second search and answer when the first finds nothing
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
# Accounts (usernames) whose WEBSITE logins act as the admin. Empty: the
# admin panel works only inside Telegram. Without this an account the admin
# once signed into in Telegram (say, to test a customer's login) would give
# anyone with that account's password the admin's identity on the website.
ADMIN_WEB_USERNAMES = {
    x.strip().lower() for x in os.environ.get("ADMIN_WEB_USERNAMES", "").split(",") if x.strip()
}
SUPPORT_ADMIN_USERNAME = os.environ.get("SUPPORT_ADMIN_USERNAME", "").lstrip("@").strip()

# Free-tier DAILY caps on the AI-heavy features -- see subscriptions.py.
# A request that fails is refunded, so these count only answers delivered.
# Dose lookup, calculators and the glossary stay free and uncapped since
# they don't call Claude. Drug interaction checks no longer do either (they
# read a fixed database, interaction_db.py): free and unlimited for everyone.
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
# Drug interaction checks read a fixed database (no AI, no cost): unlimited for
# everyone, with or without a plan (owner, 24 Dec 2026; guests had 3 a week).
# None = no cap.
FREE_DAILY_INTERACTIONS = None
# Flashcard generation used to draw from the summaries allowance, which
# confused users ("why did making cards use up a summary?").
FREE_DAILY_FLASHCARD_SETS = 0
# Patient practice cases: guests none (each is a whole AI conversation).
FREE_DAILY_CASES = 0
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

# Medic SalesBot: 📚 Requested Books are bought there; plans there or in this
# site's checkout (checkout.py, whose orders it approves too). Shown on
# every "get an account / upgrade" button and limit message. No leading "@".
SALES_BOT_USERNAME = os.environ.get("SALES_BOT_USERNAME", "MedicAccounts_bot").lstrip("@").strip()
SALES_BOT_NAME = "Medic SalesBot"

# --- Subscription tiers -------------------------------------------------
# Every account (and every Premium grant) is on one of these tiers.
#
# AI use is paid for in CREDITS: 1 credit = CREDIT_USD of real AI cost
# (what cost_ledger records for every call), so a short question uses less
# than a long one and no customer can cost more than their credits. Each
# plan gets `monthly_credits`, refilled every month on the day the plan
# started. At 0, AI features pause until the refill (calculators, dose
# lookup, the reader keep working) -- unless the account has extra credits
# from a pack (CREDIT_PACKS), which are used after the monthly ones and
# don't reset.
#
# What else a tier sets:
#   shelf_books  books kept on the shelf at once (None = unlimited)
#   multi_book   asking several books in one question
#   daily_cases  patient practice cases a day (case_practice.py). A cap
#                on top of credits: one case is a whole conversation, so
#                this keeps a heavy user's month of credits from going on
#                cases alone. A case reused from the library costs ~nothing
#                but still counts.
#   devices      devices signed in at once (the Telegram account counts as
#                one); signing in on one more signs the oldest out. 1 on
#                every plan: one login at a time, so an account can't be
#                shared.
#   prices_usd   what the plan sells for, by days (the sale itself happens
#                in the sales bot above). Only the lengths in SALE_DURATIONS
#                are shown to customers; the others are kept for later.
#
# Credits are set so a customer who uses all of them every month still
# costs well under what they pay: a month of credits is $1.50 / $3.50 /
# $7 of AI against $5 / $10 / $19 a month ($4 / $8.33 / $16.33 a month on
# 3 months), and ~70% of the yearly
# price (150 x 12 = $18 of $29, 350 x 12 = $42 of $59, 700 x 12 = $84 of $119).
CREDIT_USD = 0.01
TIERS = {
    "basic": {
        "daily_cases": 1,
        "label": "Basic",
        "blurb": "For light use",
        "monthly_credits": 150,
        "shelf_books": 5,
        "multi_book": False,
        "devices": 1,
        "prices_usd": {30: 5, 90: 12, 180: 16, 365: 29},
    },
    "pro": {
        "daily_cases": 3,
        "label": "Pro",
        "blurb": "For moderate use",
        "monthly_credits": 350,
        "shelf_books": 30,
        "multi_book": True,
        "devices": 1,
        "prices_usd": {30: 10, 90: 25, 180: 34, 365: 59},
    },
    "max": {
        "daily_cases": 5,
        "label": "Max",
        "blurb": "For heavy use",
        "monthly_credits": 700,
        "shelf_books": None,
        "multi_book": True,
        "devices": 1,
        "prices_usd": {30: 19, 90: 49, 180: 69, 365: 119},
    },
}
TIER_ORDER = ("basic", "pro", "max")
# Plan lengths on sale now (days): 1 and 3 months while sales are studied.
# Add 180 / 365 back here to show the 6-month and yearly prices again.
SALE_DURATIONS = (30, 90)
# Accounts and Premium grants made before tiers existed are on this tier,
# so nobody loses a feature they already had.
DEFAULT_TIER = "pro"

# Extra credits, sold in the sales bot and added by the admin (Users tab).
# Priced a little above what a credit costs inside a plan, so upgrading
# stays the better deal for steady heavy use. Worst-case cost = credits x
# CREDIT_USD ($1 / $3 / $7).
CREDIT_PACKS = [
    {"credits": 100, "price_usd": 2},
    {"credits": 300, "price_usd": 5},
    {"credits": 700, "price_usd": 10},
]

# Rough credit cost of common actions, only to tell customers what their
# credits are worth ("about 40 questions left"). Real use is metered from
# the AI services' token counts.
CREDIT_ESTIMATES = {"question": 2, "summary": 5, "interaction": 8}

# 🎁 Free Basic time (owner, 17 Dec 2026: "first 3 days with basic limits and free 15 days of basic with every 1 year
# iMD subscription"; promos.py). Both are a Telegram user's own Basic days (premium_source "trial" / "imd_gift") with
# fewer AI credits than a paid Basic month, so a free taste can't cost much: the trial's TRIAL_CREDITS, and
# IMD_GIFT_CREDITS for each iMD bonus (half a month's Basic credits for half a month). Everything else is Basic.
TRIAL_DAYS = 3
TRIAL_CREDITS = 50
IMD_GIFT_DAYS = 15
IMD_GIFT_CREDITS = 75
# The same trial for a website guest (owner, 17 Dec 2026: "include website customers as well"; promos.start_web_trial).
# A guest is anonymous, so it is also limited by network: WEB_TRIALS_PER_NETWORK trials per client network (an
# IPv4 address, an IPv6 /64) ever (owner, 25 Dec 2026: 5, was 1: hospitals, universities and phone networks share an
# address; a trial a Telegram person started in the Mini App counts for its network too), and at most WEB_TRIALS_PER_DAY new website trials a day in all.
WEB_TRIALS_PER_DAY = 100
WEB_TRIALS_PER_NETWORK = 5
# A website guest's own uploads (its trial) are limited to this size per book, and are deleted when its trial ends
# (promos.purge_guest_books): the volume's space is for paying customers.
WEB_TRIAL_MAX_UPLOAD_MB = 100


# Claude/Voyage per-million-token USD prices, used only to estimate spend
# for the admin cost dashboard (cost_ledger.py) -- NOT sent to either API.
# Update these if Anthropic/Voyage change their published rates.
CLAUDE_INPUT_PRICE_PER_MILLION_USD = 2.0
CLAUDE_OUTPUT_PRICE_PER_MILLION_USD = 10.0
# Per-model prices (input, output) by model-name prefix; a model not listed
# uses the two values above.
CLAUDE_MODEL_PRICES_USD = {
    "claude-haiku-4-5": (1.0, 5.0),
    "claude-haiku-5-5": (0.10, 0.50),
}
# Prompt caching: a cache write costs 1.25x the input price, a cache read 0.1x.
CLAUDE_CACHE_WRITE_MULTIPLIER = 1.25
CLAUDE_CACHE_READ_MULTIPLIER = 0.10
VOYAGE_PRICE_PER_MILLION_USD = 0.12         # voyage-context-4
VOYAGE_RERANK_PRICE_PER_MILLION_USD = 0.05  # rerank-2.5

# How many of the most recent server-side exceptions the admin panel's
# "Recent errors" view keeps around (see bot.py's global_error_handler).
MAX_RECENT_ERRORS = 50

# How many of the most recent 🐞 Report a problem submissions the admin
# panel's "Reported problems" view keeps around (see admin_log.py).
MAX_RECENT_REPORTS = 100


