"""
TEMPORARY: would Claude Haiku 5.5 do the small jobs as well as the models
they run on now? Remove once the choice is made.

Runs once, by itself, after a deploy (start_once), through the real prompts:

* translations (now Haiku 4.5): interface labels into three languages, and
  search-box queries -- checked for kept emoji and numbers, then scored
  blind by the main model;
* small jobs (now the main model): question-to-English for book search,
  drug-name matching and the medical-book check -- against known answers,
  the first one also scored blind.

Everything is written to the service log with the marker "MODEL TRIAL" and
kept in STORAGE_DIR/_admin/model_trial_v1.json. Nothing users see changes.
"""

import asyncio
import json
import logging
import os
import random
import re
import threading
import time

import book_check
import cost_ledger
import name_resolver
import pdf_qa
import ui_text
import web_sources
from config import ADMIN_USER_IDS, CLAUDE_MODEL, STORAGE_DIR, TRANSLATION_MODEL

logger = logging.getLogger(__name__)

CANDIDATE = "claude-haiku-5-5"
_RESULT_PATH = os.path.join(STORAGE_DIR, "_admin", "model_trial_v2.json")

LANGUAGES = ["Persian", "Arabic", "Turkish"]
LABELS = [
    "📚 My Books", "💊 Drug LookUp", "⚠️ Check interactions", "🩺 Start a new patient case",
    "Generate 12 flashcards", "Summarize pages 10–25", "Quiz: 10 questions · medium difficulty",
    "Daily limit reached: 3 of 3 patient cases used today", "Your plan renews in 14 days",
    "Max dose: 1,000 mg every 6 hours (4 g/day)", "Creatinine clearance below 30 mL/min: reduce the dose by 50%",
    "Potassium 5.8 mmol/L (high)", "INR 2.5–3.5", "ECG", "Order a test", "Bookmark this page",
    "Divide into chapters", "No interaction found", "Contraindicated", "Ask a question about this book",
    "Boxed warning", "Loading dose", "Renal impairment", "Take with food",
]

SEARCH_QUESTIONS = [
    "What is the first-line treatment for community-acquired pneumonia in adults?",
    "Can I give ceftriaxone to a patient with a penicillin allergy?",
    "metformin: is it safe when eGFR is below 30?",
    "How long should dual antiplatelet therapy continue after a drug-eluting stent?",
    "warfarin: which antibiotics raise the INR?",
    "What are the diagnostic criteria for diabetic ketoacidosis?",
    "lithium: what monitoring is needed and how often?",
    "Is apixaban better than warfarin for stroke prevention in atrial fibrillation?",
]

# (question, language, [groups: every group needs one of its terms in the English rendering])
REWRITES = [
    ("درمان خط اول فشار خون بالا در بیماران دیابتی چیست؟", "Persian", [["hypertension", "blood pressure"], ["diabet"], ["first"]]),
    ("عوارض جانبی متفورمین چیست؟", "Persian", [["metformin"], ["side effect", "adverse"]]),
    ("در صفحه ۱۱۰ درباره نارسایی قلبی چه نوشته شده است؟", "Persian", [["110"], ["heart failure"]]),
    ("معیارهای تشخیص کتواسیدوز دیابتی چیست؟", "Persian", [["ketoacidosis"], ["criteria", "diagnos"]]),
    ("دوز آموکسی‌سیلین برای کودک ۲۰ کیلوگرمی چقدر است؟", "Persian", [["amoxicillin"], ["20"], ["dos"]]),
    ("ما هي أعراض الانصمام الرئوي؟", "Arabic", [["pulmonary embol"], ["symptom", "sign", "presentation", "manifest"]]),
    ("ما هو علاج احتشاء عضلة القلب الحاد؟", "Arabic", [["myocardial infarction"], ["treat", "manag", "therap"]]),
    ("ما هي موانع استعمال الوارفارين؟", "Arabic", [["warfarin"], ["contraindication"]]),
    ("Akut böbrek hasarının nedenleri nelerdir?", "Turkish", [["acute kidney injury", "acute renal"], ["cause", "etiolog", "aetiolog"]]),
    ("Tip 2 diyabette ilk basamak tedavi nedir?", "Turkish", [["type 2 diabetes"], ["first"]]),
    ("Hiponatremi nasıl düzeltilir ve saatte kaç mEq/L artırılmalıdır?", "Turkish", [["hyponatr"], ["meq"]]),
]

# (what the user typed, accepted generic names; [] = not a medication)
DRUG_NAMES = [
    ("تایلنول", ["acetaminophen", "paracetamol"]), ("آموکسی سیلین", ["amoxicillin"]), ("metofm", ["metformin"]),
    ("Glucophage", ["metformin"]), ("لازیکس", ["furosemide"]), ("Coumadin", ["warfarin"]),
    ("atorvastatine", ["atorvastatin"]), ("پروپرانولول", ["propranolol"]), ("Zoloft", ["sertraline"]),
    ("clonaz", ["clonazepam"]), ("Nexium", ["esomeprazole"]), ("اومپرازول", ["omeprazole"]),
    ("Lipitor", ["atorvastatin"]), ("sertralin", ["sertraline"]), ("Ventolin", ["albuterol", "salbutamol"]),
    ("وارفارين", ["warfarin"]), ("ايبوبروفين", ["ibuprofen"]), ("Plavix", ["clopidogrel"]),
    ("lisinoprl", ["lisinopril"]), ("Lasix", ["furosemide"]), ("parol", ["acetaminophen", "paracetamol"]),
    ("pizza margherita", []), ("asdfghjkl", []),
]

# (file name, pages, page text, medical?)
BOOKS = [
    ("harrison_ch.pdf", 3800, "Chapter 269 Ischemic Heart Disease. Ischemic heart disease (IHD) is a condition in which there is an inadequate supply of blood and oxygen to a portion of the myocardium; it typically occurs when there is an imbalance between myocardial oxygen supply and demand. The most common cause of myocardial ischemia is atherosclerotic disease of an epicardial coronary artery.", True),
    ("pharm.pdf", 900, "Beta-lactam antibiotics inhibit bacterial cell wall synthesis by binding to penicillin-binding proteins. Resistance arises through beta-lactamase production, altered PBPs, or decreased permeability. Adverse effects include hypersensitivity reactions, and dose adjustment is required in renal impairment.", True),
    ("nursing_guide.pdf", 420, "Fundamentals of Nursing. Before administering any medication the nurse verifies the six rights: right patient, right drug, right dose, right route, right time and right documentation. Pressure injury risk is assessed on admission using the Braden scale.", True),
    ("mcq.pdf", 310, "Question 14. A 62-year-old man presents with crushing chest pain radiating to the left arm. ECG shows ST elevation in leads II, III and aVF. Which artery is most likely occluded? A) Left anterior descending B) Right coronary C) Left circumflex D) Left main. Answer: B.", True),
    ("dental.pdf", 600, "The maxillary first molar typically has three roots: mesiobuccal, distobuccal and palatal. Local anaesthesia for extraction is achieved by buccal infiltration and a palatal injection. Periodontal ligament fibres attach cementum to alveolar bone.", True),
    ("vet.pdf", 750, "Canine parvovirus enteritis presents with vomiting, haemorrhagic diarrhoea and leukopenia in unvaccinated puppies. Treatment is supportive: intravenous crystalloids, antiemetics and broad-spectrum antibiotics for secondary bacteraemia.", True),
    ("biochem.pdf", 560, "Clinical Biochemistry. Deficiency of glucose-6-phosphatase causes von Gierke disease, presenting in infancy with severe fasting hypoglycaemia, lactic acidosis and hepatomegaly. Phenylketonuria results from deficiency of phenylalanine hydroxylase and is detected by newborn screening.", True),
    ("medlaw.pdf", 280, "Medical Law and Ethics. Valid consent to treatment requires capacity, adequate information and voluntariness. A competent adult may refuse life-saving treatment. The standard of care in clinical negligence is judged against a responsible body of medical opinion.", True),
    ("novel.pdf", 340, "It was a truth she had known since childhood, though she had never said it aloud. The rain came down over the harbour as Elena closed the shop, and somewhere behind the church a dog was barking at nothing. She thought of her brother, and of the letter she had not answered.", False),
    ("python.pdf", 520, "Chapter 5 Functions. A function is defined with the def keyword. Arguments may be positional or keyword, and default values are evaluated once at definition time. List comprehensions provide a concise way to build lists: squares = [x * x for x in range(10)].", False),
    ("finance.pdf", 610, "Corporate Finance. The weighted average cost of capital is the average rate a company pays to finance its assets, weighted by the proportion of debt and equity. Net present value discounts future cash flows at the required rate of return; projects with positive NPV create shareholder value.", False),
    ("cookbook.pdf", 190, "Slow-roasted lamb shoulder. Rub the lamb with garlic, rosemary and olive oil, then roast at 160C for four hours until the meat falls from the bone. Serve with roasted potatoes and a mint sauce. Serves six.", False),
    ("physics.pdf", 480, "Newton's second law states that the net force on a body equals its mass times its acceleration. A projectile launched at an angle follows a parabolic path when air resistance is neglected. Worked example 3.2: a 2 kg block slides down a frictionless incline of 30 degrees.", False),
    ("law.pdf", 700, "Contract Law. A contract requires offer, acceptance, consideration and an intention to create legal relations. A misrepresentation that induces a party to enter the contract may allow rescission. Damages for breach aim to put the claimant in the position as if the contract had been performed.", False),
    ("history.pdf", 450, "The Congress of Vienna in 1815 redrew the map of Europe after the Napoleonic wars. The great powers sought a balance that would prevent any one state from dominating the continent, and the settlement held, with interruptions, for nearly a century.", False),
    ("selfhelp.pdf", 230, "Seven habits to transform your mornings. Wake up at five, write down three things you are grateful for, and decide on the single most important task of the day. Success is not an accident: it is the sum of small disciplines repeated daily.", False),
]

_EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿]")
_NUM = re.compile(r"\d+(?:[.,]\d+)*")
_FOLD = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def _judge(system: str, user: str, max_tokens: int = 8000):
    from pdf_processor import client

    response = client.messages.create(
        model=CLAUDE_MODEL, thinking={"type": "disabled"}, max_tokens=max_tokens, system=system,
        messages=[{"role": "user", "content": user}],
    )
    cost_ledger.record_claude_response("model_trial_judge", response)
    raw = "".join(b.text for b in response.content if b.type == "text").strip()
    m = re.search(r"\[.*\]", raw, re.S)
    try:
        return json.loads(m.group(0) if m else raw)
    except ValueError:
        logger.warning("MODEL TRIAL judge reply unreadable (stop=%s): %s", getattr(response, "stop_reason", None), raw[:1500])
        raise


def _blind(items: list[dict], task: str) -> dict:
    """
    items: [{"source", "current", "candidate"}]. Each pair is shown to the judge as A/B in a random order.
    Returns {"current": avg, "candidate": avg, "wins": {...}, "notes": [...]}.
    """
    flips = [random.random() < 0.5 for _ in items]
    rows = [
        {"n": i + 1, "source": it["source"], "A": it["candidate"] if f else it["current"],
         "B": it["current"] if f else it["candidate"]}
        for i, (it, f) in enumerate(zip(items, flips))
    ]
    system = (
        f"You are checking the output of two programs (A and B) for a medical study app. Task they were given: {task}\n"
        "For every numbered item, score A and B from 0 to 10 for how well each did the task (a wrong medical term, a "
        "changed number or a lost meaning is a serious error; style differences are not errors), and say which is "
        "better. Identical or equally good outputs are \"same\".\n"
        'Reply with ONLY a JSON array, no markdown fences: [{"n": 1, "A": 0-10, "B": 0-10, "better": "A"|"B"|"same", '
        '"issue": "the worst error, naming A or B; empty if none"}]'
    )
    verdicts = _judge(system, json.dumps(rows, ensure_ascii=False))
    by_n = {v.get("n"): v for v in verdicts if isinstance(v, dict)}
    cur, cand, wins, notes = [], [], {"current": 0, "candidate": 0, "same": 0}, []
    for i, f in enumerate(flips):
        v = by_n.get(i + 1)
        if not v:
            continue
        a, b = float(v.get("A") or 0), float(v.get("B") or 0)
        cur.append(b if f else a)
        cand.append(a if f else b)
        better = v.get("better")
        who = "same" if better not in ("A", "B") else ("candidate" if (better == "A") == f else "current")
        wins[who] += 1
        if v.get("issue"):
            letter_of = {"A": "candidate" if f else "current", "B": "current" if f else "candidate"}
            notes.append(f"#{i + 1} (A={letter_of['A']}, B={letter_of['B']}): {str(v['issue'])[:300]}")
    avg = lambda xs: round(sum(xs) / len(xs), 2) if xs else None  # noqa: E731
    return {"current": avg(cur), "candidate": avg(cand), "wins": wins, "judged": len(cur), "notes": notes}


def _blind_safe(items: list[dict], task: str) -> dict:
    for attempt in (1, 2):
        try:
            return _blind(items, task)
        except Exception as e:
            err = repr(e)[:200]
    return {"judge_error": err}


def _kept(src: str, out: str) -> bool:
    """Emoji and numbers of the English label are all in the translation."""
    if sorted(_EMOJI.findall(src)) != sorted(_EMOJI.findall(out)):
        return False
    return sorted(_NUM.findall(src)) == sorted(_NUM.findall(out.translate(_FOLD)))


def _translations() -> dict:
    out = {}
    for lang in LANGUAGES:
        cur = ui_text._translate_chunk(lang, LABELS, model=TRANSLATION_MODEL)
        cand = ui_text._translate_chunk(lang, LABELS, model=CANDIDATE)
        items = [{"source": s, "current": cur.get(s, ""), "candidate": cand.get(s, "")} for s in LABELS]
        res = _blind_safe(items, f"translate each English interface label of a medical study app into {lang}: short, "
                            "with the medical wording clinicians use in that language, emoji and numbers unchanged")
        res["missing"] = {"current": sum(1 for s in LABELS if not cur.get(s)), "candidate": sum(1 for s in LABELS if not cand.get(s))}
        res["emoji_or_number_changed"] = {
            "current": [s for s in LABELS if cur.get(s) and not _kept(s, cur[s])],
            "candidate": [s for s in LABELS if cand.get(s) and not _kept(s, cand[s])],
        }
        res["pairs"] = items
        out[lang] = res
    return out


def _search_terms() -> dict:
    async def both():
        cur = [await web_sources.search_terms(q, model=TRANSLATION_MODEL) for q in SEARCH_QUESTIONS]
        cand = [await web_sources.search_terms(q, model=CANDIDATE) for q in SEARCH_QUESTIONS]
        return cur, cand

    cur, cand = asyncio.run(both())
    items = [{"source": q, "current": a, "candidate": b} for q, a, b in zip(SEARCH_QUESTIONS, cur, cand)]
    res = _blind(items, "turn the question into a short search query for a medical website's search box: 2 to 6 "
                        "key English medical terms, no question words, quotes or operators")
    res["pairs"] = items
    return res


def _rewrites() -> dict:
    async def both():
        cur = [await pdf_qa.translate_question_for_search(q, lang) for q, lang, _ in REWRITES]
        cand = [await pdf_qa.translate_question_for_search(q, lang, model=CANDIDATE) for q, lang, _ in REWRITES]
        return cur, cand

    cur, cand = asyncio.run(both())

    def ok(text: str, groups) -> bool:
        t = text.lower()
        return all(any(term in t for term in g) for g in groups)

    items = [{"source": q, "current": a, "candidate": b} for (q, _, _), a, b in zip(REWRITES, cur, cand)]
    res = _blind(items, "translate the question into English for searching an English medical textbook: standard "
                        "clinical terms, every number kept exactly (written with digits 0-9), nothing added")
    res["has_key_terms"] = {
        "current": sum(ok(a, g) for (_, _, g), a in zip(REWRITES, cur)),
        "candidate": sum(ok(b, g) for (_, _, g), b in zip(REWRITES, cand)),
        "of": len(REWRITES),
        "candidate_missed": [b for (_, _, g), b in zip(REWRITES, cand) if not ok(b, g)],
        "current_missed": [a for (_, _, g), a in zip(REWRITES, cur) if not ok(a, g)],
    }
    res["pairs"] = items
    return res


def _drug_names() -> dict:
    def ok(got: list[str], want: list[str]) -> bool:
        if not want:
            return not got
        return bool(got) and any(w in got[0].lower() for w in want)

    rows, score = [], {"current": 0, "candidate": 0}
    for typed, want in DRUG_NAMES:
        row = {"typed": typed, "want": want}
        for who, model in (("current", None), ("candidate", CANDIDATE)):
            try:
                got = name_resolver.resolve_drug_names(typed, model=model)
            except Exception as e:
                got = [f"ERROR {e}"]
            row[who] = got
            score[who] += ok(got, want)
        rows.append(row)
    return {"correct": score, "of": len(DRUG_NAMES), "rows": rows,
            "differ": [r for r in rows if ok(r["current"], r["want"]) != ok(r["candidate"], r["want"])]}


def _book_checks() -> dict:
    rows, score = [], {"current": 0, "candidate": 0}
    for filename, pages, text, medical in BOOKS:
        row = {"file": filename, "want": medical}
        for who, model in (("current", None), ("candidate", CANDIDATE)):
            v = book_check.judge_sample(text, pages, filename, "", model=model)
            row[who] = v.get("medical")
            row[who + "_subject"] = v.get("subject")
            score[who] += v.get("medical") is medical
        rows.append(row)
    return {"correct": score, "of": len(BOOKS), "rows": rows, "differ": [r for r in rows if r["current"] != r["candidate"]]}


def _costs_since(ts: float, user_id: int) -> dict:
    """{feature: {model: {"usd", "calls"}}} for this trial's calls."""
    out = {}
    try:
        with open(cost_ledger._LOG_PATH) as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("ts", 0) < ts or e.get("user_id") != user_id:
                    continue
                row = out.setdefault(e.get("feature"), {}).setdefault(e.get("model"), {"usd": 0.0, "calls": 0})
                row["usd"] = round(row["usd"] + float(e.get("usd") or 0), 6)
                row["calls"] += 1
    except OSError:
        pass
    return out


# The trial's calls are booked to the admin, never to a customer.
_TRIAL_USER = min(ADMIN_USER_IDS) if ADMIN_USER_IDS else -77


def _run() -> None:
    token = cost_ledger.current_user.set(_TRIAL_USER)
    started = time.time()
    data = {"status": "running", "started_at": int(started), "candidate": CANDIDATE,
            "translation_model": TRANSLATION_MODEL, "main_model": CLAUDE_MODEL}
    try:
        for name, fn in (("translations", _translations),):  # the other parts ran in v1
            try:
                data[name] = fn()
            except Exception as e:
                logger.exception("Model trial: %s failed", name)
                data[name] = {"error": repr(e)[:300]}
        data["status"] = "done"
    finally:
        data["costs"] = _costs_since(started, _TRIAL_USER)
        cost_ledger.current_user.reset(token)
        try:
            os.makedirs(os.path.dirname(_RESULT_PATH), exist_ok=True)
            with open(_RESULT_PATH, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
        except OSError:
            logger.exception("Model trial: could not save the results")
        _log(data)


def _log(data: dict) -> None:
    """One short line per result, so each fits in a log line."""
    def line(label, obj):
        logger.warning("MODEL TRIAL %s: %s", label, json.dumps(obj, ensure_ascii=False)[:3500])

    line("status", {k: data.get(k) for k in ("status", "candidate", "translation_model", "main_model")})
    for lang, res in (data.get("translations") or {}).items():
        if not isinstance(res, dict) or "pairs" not in res:
            line(f"translations {lang}", res)
            continue
        line(f"translations {lang} summary", {k: v for k, v in res.items() if k not in ("pairs", "notes")})
        for n in res.get("notes", []):
            line(f"translations {lang} note", n)
        for i in range(0, len(res["pairs"]), 6):
            line(f"translations {lang} pairs", res["pairs"][i:i + 6])
    for name in ("search_terms", "rewrites"):
        res = data.get(name) or {}
        line(f"{name} summary", {k: v for k, v in res.items() if k not in ("pairs", "notes")})
        for n in res.get("notes", []):
            line(f"{name} note", n)
        for i in range(0, len(res.get("pairs", [])), 4):
            line(f"{name} pairs", res["pairs"][i:i + 4])
    for name in ("drug_names", "book_checks"):
        res = data.get(name) or {}
        line(f"{name} summary", {k: v for k, v in res.items() if k != "rows"})
        for i in range(0, len(res.get("rows", [])), 8):
            line(f"{name} rows", res["rows"][i:i + 8])
    line("costs", data.get("costs"))
    line("end", data.get("status"))


def start_once() -> None:
    """Runs the trial in a background thread, unless it has already run on this server."""
    if os.path.exists(_RESULT_PATH):
        try:
            with open(_RESULT_PATH, encoding="utf-8") as f:
                _log(json.load(f))  # again in this deploy's log
        except Exception:
            logger.exception("Model trial: saved results unreadable")
        return
    try:
        os.makedirs(os.path.dirname(_RESULT_PATH), exist_ok=True)
        with open(_RESULT_PATH, "w", encoding="utf-8") as f:
            json.dump({"status": "running"}, f)
    except OSError:
        logger.exception("Model trial: could not mark as started; not running")
        return
    threading.Thread(target=_run, daemon=True).start()
