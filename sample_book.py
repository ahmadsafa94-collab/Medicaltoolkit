"""
The sample book (owner, 25 Dec 2026): one ready book the free trial may open, so a new visitor can ask, read and study
right away without a PDF of their own. Every other specialty book stays with the plans (subscriptions.book_access).

It is the CDC's "Sexually Transmitted Infections Treatment Guidelines, 2021" (MMWR Recomm Rep 2021;70(4)): "All material
in the MMWR Series is in the public domain and may be used and reprinted without permission; citation as to source,
however, is appreciated." The file in sample/ is its first 137 pages, unchanged: everything but the reference list (which starts on the last of them).

ensure() puts it in the specialty library once, at the start (webapp_api.backfill_shared_chapters, which then indexes
it). An admin can remove it there like any other book: it isn't added again, and the app stops offering it.
"""

import logging
import os
import shutil

import shared_library

logger = logging.getLogger(__name__)

BOOK_ID = "shsamplecdcsti21"
TITLE = "CDC STI Treatment Guidelines (2021)"
SPECIALTY = "Infectious Diseases"
SOURCE = "Source: CDC, MMWR Recomm Rep 2021;70(4), public domain. Medical Toolkit isn't affiliated with the CDC."
FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sample", "cdc_sti_guidelines_2021.pdf")
PAGES = 137
EXAMPLES = [
    "How is pelvic inflammatory disease treated in outpatients?",
    "Treatment of syphilis in pregnancy with a penicillin allergy?",
    "First-line treatment for uncomplicated gonorrhea, with doses?",
]
_STARTS = [
    ("Introduction and Methods", 3), ("Clinical Prevention Guidance", 4), ("STI Detection Among Special Populations", 13),
    ("HIV Infection", 26), ("Diseases Characterized by Genital, Anal, or Perianal Ulcers", 29), ("Syphilis", 41),
    ("Management of Persons Who Have a History of Penicillin Allergy", 58),
    ("Diseases Characterized by Urethritis and Cervicitis", 62), ("Chlamydial Infections", 67), ("Gonococcal Infections", 73),
    ("Mycoplasma genitalium", 82), ("Vulvovaginal Itching, Burning, Irritation, Odor, or Discharge", 84),
    ("Pelvic Inflammatory Disease", 96), ("Epididymitis", 100), ("Human Papillomavirus Infections", 102),
    ("Viral Hepatitis", 115), ("Proctitis, Proctocolitis, and Enteritis", 126), ("Ectoparasitic Infections", 128),
    ("Sexual Assault and Abuse and STIs", 130),
]


def ensure() -> bool:
    """Add the book to the specialty library, once ever. True when it was added now."""
    if shared_library.was_seeded(BOOK_ID) or not os.path.exists(FILE):
        return False
    import book_store
    from pdf_processor import compute_chapter_ranges
    dest = os.path.join(shared_library.BOOKS_DIR, f"{BOOK_ID}.pdf")
    os.makedirs(shared_library.BOOKS_DIR, exist_ok=True)
    shutil.copyfile(FILE, dest)
    shared_library.add_book(SPECIALTY, TITLE, dest, PAGES, added_by=0, book_id=BOOK_ID)
    shared_library.set_chapters(BOOK_ID, compute_chapter_ranges([{"title": t, "start_page": p} for t, p in _STARTS], PAGES))
    shared_library.mark_seeded(BOOK_ID)
    book_store.upload_async(dest)   # the lasting copy, in the bucket
    logger.info("The sample book was added to the specialty library")
    return True


def ready() -> bool:
    """In the library and searchable."""
    return bool((shared_library.get_book(BOOK_ID) or {}).get("qa_indexed"))


def for_user(user_id: int) -> dict | None:
    """What the app shows someone on the free trial: {book_id, title, specialty, examples, source}. None for anyone else
    (a plan opens the whole library; without a plan or trial it is locked like the others), or while it isn't ready."""
    import subscriptions
    if not ready() or subscriptions.library_access(user_id) or not subscriptions.book_access(user_id, BOOK_ID):
        return None
    book = shared_library.get_book(BOOK_ID)
    return {"book_id": BOOK_ID, "title": book["title"], "specialty": book["specialty"], "examples": EXAMPLES, "source": SOURCE}


def offer(user_id: int) -> None:
    """The chat lists only books the user has an entry for: give someone on the trial theirs."""
    import library
    if for_user(user_id):
        library.upsert_shared_ref(user_id, BOOK_ID, shared_library.get_book(BOOK_ID))
