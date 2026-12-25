"""
The sample book (owner, 25 Dec 2026): one ready book the free trial may open, so a new visitor can ask, read and study
right away without a PDF of their own. Every other specialty book stays with the plans (subscriptions.book_access).

It is an excerpt of "Health Alterations" (Open RN, WisTech Open, 2025, eds. Ernstmeyer & Christman), a textbook of common
conditions by body system, for every specialty (owner, 25 Dec 2026: "general medicine where all specialities can use";
before it, the CDC's STI guidelines, which stay in the library as an ordinary specialty book). Licence: CC BY 4.0, which
allows commercial use with credit, a link to the licence and a note of what was changed: SOURCE and the file's first page
carry them. Left out of the file in sample/: chapters 1 and 12, the introductions, anatomy reviews, learning activities,
answer key and glossaries, and the 11 pictures whose own licence is non-commercial, no-derivatives, fair use or a stock
photo's. Any new excerpt must leave those out too.

ensure() puts it in the specialty library once, at the start (webapp_api.backfill_shared_chapters, which then indexes
it). An admin can remove it there like any other book: it isn't added again, and the app stops offering it.
"""

import logging
import os
import shutil

import shared_library

logger = logging.getLogger(__name__)

BOOK_ID = "shsampleopenrn25"
TITLE = "Health Alterations (Open RN, 2025)"
SPECIALTY = "Internal Medicine"
SOURCE = ("Source: Health Alterations, eds. Ernstmeyer & Christman, © 2025 WisTech Open, CC BY 4.0 (creativecommons.org/licenses/by/4.0). "
          "Excerpt; some pictures left out. Its authors don't endorse Medical Toolkit.")
FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sample", "open_rn_health_alterations_2025.pdf")
PAGES = 1146
EXAMPLES = [
    "How do stable angina and acute coronary syndrome differ?",
    "How do DKA and HHS differ, and how is each treated?",
    "Which lab results point to iron deficiency anemia?",
]
_STARTS = [
    ("2.2 Basic Concepts Related to Surgery", 2),
    ("2.3 Preoperative Nursing Care", 38),
    ("2.4 Intraoperative Nursing Care", 63),
    ("2.5 Postoperative Nursing Care", 72),
    ("3.2 Review of Hematology Anatomy & Physiology", 90),
    ("3.3 General Hematological System Assessment", 104),
    ("3.5 Anemia", 126),
    ("3.6 Iron-Deficiency Anemia", 138),
    ("3.7 Vitamin B12 and Folate Deficiency Anemia", 153),
    ("3.8 Sickle Cell Disease", 165),
    ("3.9 Polycythemia", 183),
    ("3.10 Thrombocytopenia", 192),
    ("3.11 Leukopenia", 202),
    ("3.12 Aplastic Anemia", 209),
    ("4.3 Cancer", 216),
    ("4.4 Applying the Nursing Process to Cancer Treatment", 246),
    ("4.5 Autoimmune and Hypersensitivity Reactions", 257),
    ("4.6 Systemic Lupus Erythematosus", 266),
    ("5.3 General Cardiovascular System Assessment", 273),
    ("5.5 Hypertension", 309),
    ("5.6 Arteriosclerosis & Atherosclerosis", 319),
    ("5.7 Coronary Artery Disease", 327),
    ("5.8 Heart Failure", 347),
    ("5.9 Peripheral Arterial Disease", 359),
    ("5.10 Venous Insufficiency", 369),
    ("5.11 Deep Vein Thrombosis", 374),
    ("5.12 Aneurysm", 384),
    ("5.13 Infective Endocarditis", 393),
    ("6.3 General Respiratory System Assessment and Interventions", 399),
    ("6.5 Asthma", 441),
    ("6.6 COPD", 466),
    ("6.7 Pneumonia", 484),
    ("6.8 Lung Cancer", 497),
    ("6.9 Tuberculosis", 508),
    ("6.10 Respiratory Viral Infections", 518),
    ("6.11 Other Disorders of Head and Neck", 531),
    ("7.3 General Endocrine System Assessment", 536),
    ("7.5 Diabetes Mellitus", 545),
    ("7.6 Thyroid Disorders", 586),
    ("7.7 Adrenal Disorders", 605),
    ("7.8 Parathyroid Disorders", 623),
    ("8.3 General Urinary System Assessment", 627),
    ("8.5 Acute Renal Failure", 641),
    ("8.6 Chronic Kidney Disease", 653),
    ("8.7 Cystitis", 664),
    ("8.8 Pyelonephritis", 674),
    ("8.9 Glomerulonephritis", 681),
    ("8.10 Urinary Incontinence", 688),
    ("8.11 Urolithiasis", 696),
    ("8.12 Benign Prostate Hypertrophy", 704),
    ("8.13 Bladder and Prostate Cancer", 715),
    ("9.3 General Nervous System Assessment", 728),
    ("9.5 Alzheimer's Disease", 749),
    ("9.6 Parkinson’s Disease", 772),
    ("9.7 Seizures and Epilepsy", 789),
    ("9.8 Meningitis", 804),
    ("9.9 Cerebrovascular Accident", 814),
    ("9.10 Multiple Sclerosis", 833),
    ("9.11 Myasthenia Gravis", 846),
    ("9.12 Other Nervous System Disorders", 858),
    ("10.3 General Musculoskeletal System Assessment", 874),
    ("10.5 Amputation", 884),
    ("10.6 Fracture", 894),
    ("10.7 Osteoarthritis", 921),
    ("10.8 Osteoporosis", 935),
    ("10.9 Rheumatoid Arthritis", 943),
    ("10.10 Other Musculoskeletal Disorders", 954),
    ("11.3 General Assessment of the Gastrointestinal System", 979),
    ("11.5 Appendicitis", 1009),
    ("11.6 Cholecystitis", 1019),
    ("11.7 Gastroenteritis", 1028),
    ("11.8 Diverticulitis", 1037),
    ("11.9 Gastroesophageal Reflux Disease", 1048),
    ("11.10 Peptic Ulcer Disease", 1062),
    ("11.11 Inflammatory Bowel Disease", 1072),
    ("11.12 Irritable Bowel Syndrome", 1089),
    ("11.13 Bowel Obstruction", 1097),
    ("11.14 Hernia", 1110),
    ("11.15 Hepatitis", 1127),
    ("11.16 Other Gastrointestinal Disorders", 1136),
    ("Appendix A: Normal Reference Ranges", 1143),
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
