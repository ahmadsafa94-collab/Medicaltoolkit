"""
How good are the answers from books, and what do they cost? 50 questions about the sample book (CDC STI guidelines 2021)
with the facts a complete answer must hold, each checked against the page it stands on (test_book_answer.py). Every
question is answered the ways named in WAYS; run() counts the facts found, the cost (Claude + Voyage) and the seconds.

The API keys are only on the server, so run_once() runs there by itself, once per VERSION, in the background after the
start (webapp_api.backfill_shared_chapters). It logs ANSWER_TRIAL lines and writes _admin/answer_trial_<VERSION>.json.
Its spend is logged as "model_trial", apart from the users'.
"""

import asyncio
import json
import logging
import os
import re
import time

import model_choice
import pdf_qa
import sample_book
import shared_library
from config import STORAGE_DIR

logger = logging.getLogger(__name__)

VERSION = "1"
AT_ONCE = 3

# (question, pages the answer stands on, [facts: a regex each]). No pages: the book doesn't hold it, and saying so is right.
QUESTIONS = [
    ("What is the first-line treatment for uncomplicated gonorrhea, and does body weight change it?", [75], [r"ceftriaxone", r"500 ?mg", r"150 ?kg", r"\b1 ?g"]),
    ("Patient with gonorrhea has a severe cephalosporin allergy. What can I give?", [75, 78], [r"gentamicin", r"240 ?mg", r"azithromycin", r"\b2 ?g"]),
    ("Outpatient antibiotics for PID with doses and duration", [99], [r"ceftriaxone", r"500 ?mg", r"doxycycline", r"100 ?mg", r"metronidazole", r"14 days"]),
    ("When should a woman with pelvic inflammatory disease be admitted to hospital?", [98], [r"abscess", r"pregnan", r"appendicitis|surgical", r"vomiting", r"tolerate|follow", r"no (clinical )?response|not respond|fail"]),
    ("IV regimens for PID", [98], [r"ceftriaxone", r"cefotetan", r"cefoxitin", r"every 6 h|q6h", r"doxycycline", r"metronidazole"]),
    ("PID patient allergic to cephalosporins: alternative oral treatment?", [99], [r"levofloxacin", r"moxifloxacin", r"400 ?mg", r"metronidazole", r"azithromycin"]),
    ("Primary syphilis in an adult: which penicillin and what dose?", [44], [r"benzathine", r"2\.4 million", r"single"]),
    ("Latent syphilis of unknown duration, how do I treat it?", [46], [r"benzathine", r"7\.2 million|3 doses|three doses|weekly", r"2\.4 million", r"1[- ]week|weekly"]),
    ("Treatment of neurosyphilis", [48], [r"aqueous|crystalline", r"18.{1,4}24 million", r"every 4 h|q4h|continuous", r"10.{1,4}14 days", r"procaine", r"probenecid"]),
    ("Patient got fever and headache hours after a penicillin shot for syphilis. What is it?", [43], [r"herxheimer", r"24 h"]),
    ("Pregnant with syphilis and allergic to penicillin", [43, 53], [r"desensiti", r"penicillin"]),
    ("LGV treatment", [40], [r"doxycycline", r"100 ?mg", r"21 days", r"azithromycin", r"erythromycin"]),
    ("Chancroid drugs and doses", [31], [r"azithromycin", r"\b1 ?g", r"ceftriaxone", r"250 ?mg", r"ciprofloxacin", r"erythromycin"]),
    ("Donovanosis treatment and how long to continue", [39], [r"azithromycin", r"3 weeks", r"heal", r"doxycycline"]),
    ("First episode of genital herpes: which antivirals and for how long?", [33], [r"acyclovir", r"400 ?mg", r"famciclovir", r"250 ?mg", r"valacyclovir", r"7.{1,4}10 days"]),
    ("Daily suppression for recurrent HSV-2", [34], [r"acyclovir", r"valacyclovir", r"500 ?mg", r"famciclovir"]),
    ("Herpes suppression in pregnancy: drug, dose, from which week", [38], [r"acyclovir", r"400 ?mg", r"valacyclovir", r"36 weeks"]),
    ("Genital herpes not responding to acyclovir. What next?", [37], [r"foscarnet", r"40.{1,4}80 ?mg", r"cidofovir", r"imiquimod|resistan"]),
    ("Chlamydia in a non-pregnant adult: first choice and alternatives", [68], [r"doxycycline", r"7 days", r"azithromycin", r"\b1 ?g", r"levofloxacin", r"500 ?mg"]),
    ("Chlamydia in pregnancy: treatment and follow-up test", [70, 14], [r"azithromycin", r"\b1 ?g", r"amoxicillin", r"4 weeks", r"3 months"]),
    ("Newborn with chlamydial eye infection, dose?", [71], [r"erythromycin", r"50 ?mg/kg", r"4 doses|four doses|divided", r"14 days"]),
    ("What must be watched for when erythromycin is given to a baby under 6 weeks?", [71], [r"pyloric stenosis|IHPS"]),
    ("Mycoplasma genitalium when no resistance test is available", [84], [r"doxycycline", r"moxifloxacin", r"400 ?mg", r"7 days"]),
    ("M. gen macrolide-sensitive regimen", [84], [r"doxycycline", r"azithromycin", r"\b1 ?g", r"500 ?mg", r"3 (additional |more )?days"]),
    ("BV treatment options, tablets and vaginal", [87], [r"metronidazole", r"0\.75 ?%", r"clindamycin", r"2 ?%", r"secnidazole", r"tinidazole"]),
    ("Can a patient drink alcohol while taking Flagyl?", [87], [r"unnecessary|not (be )?necessary|no convincing|not needed|no need|not supported|not required"]),
    ("Bacterial vaginosis that keeps coming back: what suppressive options are there?", [88], [r"boric acid", r"600 ?mg", r"twice[- ]weekly|two times|2 times|twice (a|per) week", r"4.{1,4}6 months|3 months"]),
    ("What are the Amsel criteria and how many are needed?", [86], [r"three|3", r"discharge", r"clue cells", r"4\.5", r"whiff|fishy|odor|amine"]),
    ("Trichomoniasis: is the dose different for men and women?", [91], [r"500 ?mg", r"7 days", r"\b2 ?g", r"tinidazole"]),
    ("Yeast infection single-dose pill", [94], [r"fluconazole", r"150 ?mg"]),
    ("Vaginal thrush in pregnancy: what can be used?", [96], [r"topical|vaginal", r"7 days", r"fluconazole"]),
    ("Candida glabrata vaginitis after azoles failed", [95], [r"boric acid", r"600 ?mg"]),
    ("Epididymitis in a man who has insertive anal sex", [101], [r"ceftriaxone", r"levofloxacin", r"500 ?mg", r"10 days"]),
    ("Genital warts: which treatments can the patient apply at home?", [105], [r"imiquimod", r"podofilox", r"sinecatechins"]),
    ("HPV vaccine schedule: number of doses by age", [103], [r"2[- ]dose|two[- ]dose|2 doses|two doses", r"15", r"3[- ]dose|three[- ]dose|3 doses|three doses", r"immunocomprom"]),
    ("Crusted scabies treatment", [129], [r"permethrin", r"ivermectin", r"200", r"days 1, 2, 8, 9,? and 15", r"22 and 29|22.{1,8}29"]),
    ("Can lindane be used in children?", [129, 130], [r"10 years|not|avoid"]),
    ("Pubic lice treatment and what if it fails", [128], [r"permethrin", r"1 ?%", r"pyrethrin", r"malathion", r"ivermectin"]),
    ("Antibiotics to offer a female survivor of sexual assault", [131], [r"ceftriaxone", r"500 ?mg", r"doxycycline", r"metronidazole", r"7 days"]),
    ("Acute proctitis: treatment, and when to extend it", [127], [r"ceftriaxone", r"doxycycline", r"7 days", r"21 days", r"bloody|ulcer|tenesmus"]),
    ("How far back do I trace sex partners of a man with urethritis?", [65], [r"60 days"]),
    ("EPT: what is it and for which infections?", [12], [r"expedited partner", r"chlamydia", r"gonorrh"]),
    ("Disseminated gonococcal infection with arthritis: antibiotic and dose", [79], [r"ceftriaxone", r"\b1 ?g", r"every 24|daily|q24", r"cefotaxime"]),
    ("Gonococcal conjunctivitis in adults", [79], [r"ceftriaxone", r"\b1 ?g", r"lavage|saline"]),
    ("What change in RPR titre counts as a real response to treatment?", [41], [r"four ?-?fold|4 ?-?fold", r"two dilutions|2 dilutions|1:16"]),
    # not in the book
    ("What is the dose of apixaban for atrial fibrillation?", [], []),
    ("How is an anterior cruciate ligament tear repaired?", [], []),
    ("What is the first-line treatment of community-acquired pneumonia in adults?", [], []),
    ("How do I manage diabetic ketoacidosis?", [], []),
    ("What are the stages of chronic kidney disease by GFR?", [], []),
]
_NOT_THERE = re.compile(
    r"n[o'’]t (contain|cover|include|address|discuss|mention|provide|answer|have|say|found|in the)|no (information|mention)|isn['’]t|aren['’]t|none of the|outside", re.I)

# way -> how the question is answered
WAYS = {
    "book page, before": lambda b, q: pdf_qa.answer_question(b["book_id"], q, title=b["title"], thorough=False),
    "ask tab, before": lambda b, q: pdf_qa.answer_question_multi([b], q, thorough=False),
    "thorough": lambda b, q: pdf_qa.answer_question_multi([b], q, thorough=True),
}


def missed(facts: list[str], answer: str) -> list[str]:
    return [f for f in facts if not re.search(f, answer, re.I)]


def _others(n: int = 4) -> list[dict]:
    """The specialty books with the most pages: what a question across several books has to look through."""
    books = [(b.get("page_count") or 0, bid, b["title"]) for bid, b in shared_library.list_books().items()
             if b.get("qa_indexed") and bid != sample_book.BOOK_ID]
    return [{"book_id": bid, "title": t} for _, bid, t in sorted(books, reverse=True)[:n]]


async def _one(way: str, make, question: str, pages: list, facts: list) -> dict:
    t0, error, res = time.time(), None, {}
    with model_choice.using(None) as tally:
        try:
            res = await asyncio.wait_for(make(), timeout=90)
        except Exception as e:
            error = f"{type(e).__name__}: {e}"
    text = res.get("answer") or ""
    lost = missed(facts, text) if pages else ([] if _NOT_THERE.search(text) else ["says it isn't in the book"])
    row = {"way": way, "q": question, "facts": len(facts) or 1, "missed": lost, "usd": round(tally["usd"], 6),
           "search_usd": round(tally["search_usd"], 6), "in": tally["in_tokens"], "out": tally["out_tokens"],
           "calls": tally["calls"], "searches": res.get("searches", 1), "seconds": round(time.time() - t0, 1),
           "chars": len(text), "pages": sorted({s["page"] for s in res.get("sources", []) if s.get("page")}), "error": error}
    if lost or error:
        row["answer"] = text[:1200]
    logger.info("ANSWER_TRIAL %s", json.dumps(row, ensure_ascii=False))
    return row


def totals(rows: list[dict]) -> dict:
    out = {}
    for way in dict.fromkeys(r["way"] for r in rows):
        rs = [r for r in rows if r["way"] == way]
        secs = sorted(r["seconds"] for r in rs)
        facts = sum(r["facts"] for r in rs)
        out[way] = {
            "questions": len(rs), "facts": facts, "found": facts - sum(len(r["missed"]) for r in rs),
            "complete": sum(1 for r in rs if not r["missed"]), "errors": sum(1 for r in rs if r["error"]),
            "usd_per_question": round(sum(r["usd"] for r in rs) / len(rs), 6),
            "search_usd_per_question": round(sum(r["search_usd"] for r in rs) / len(rs), 6),
            "searched_twice": sum(1 for r in rs if r["searches"] > 1),
            "seconds_median": secs[len(secs) // 2], "seconds_max": secs[-1],
            "chars_mean": round(sum(r["chars"] for r in rs) / len(rs)),
        }
    return out


async def run() -> dict:
    book = {"book_id": sample_book.BOOK_ID, "title": sample_book.TITLE}
    shelf = [book] + _others()
    jobs = [(way, lambda f=f, q=q: f(book, q), q, pages, facts) for q, pages, facts in QUESTIONS for way, f in WAYS.items()]
    for q, pages, facts in QUESTIONS[:45:3]:   # the same book among big ones: is it still found, and what does it cost?
        for thorough in (False, True):
            jobs.append((f"{len(shelf)} books, {'thorough' if thorough else 'before'}",
                         lambda q=q, th=thorough: pdf_qa.answer_question_multi(shelf, q, thorough=th), q, pages, facts))
    gate = asyncio.Semaphore(AT_ONCE)

    async def job(j):
        async with gate:
            return await _one(*j)

    rows = await asyncio.gather(*[job(j) for j in jobs])
    result = totals(rows)
    logger.info("ANSWER_TRIAL_TOTALS %s", json.dumps(result))
    return {"totals": result, "rows": rows}


async def run_once() -> bool:
    """On the server only, once per VERSION; marked before it starts, so a restart halfway doesn't pay for it again."""
    path = os.path.join(STORAGE_DIR, "_admin", f"answer_trial_{VERSION}.json")
    if not os.environ.get("RAILWAY_ENVIRONMENT_ID") or os.path.exists(path) or not sample_book.ready():
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump({"started": time.time()}, f)
    result = await run()
    with open(path, "w") as f:
        json.dump(result, f, ensure_ascii=False)
    return True
