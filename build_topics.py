"""Builds the topic pages of medicaltoolkit.app (owner, 21 Dec 2026): one page per search people make, each
explaining the topic and how the app does it, ending with Try the app. Information only, no working features.

Run `python3 build_topics.py` after editing TOPICS; it writes site/topics/<slug>.html.
Every fact here must match the app (calculators.py, interaction_db.py, patients.py, plans)."""
import html
import json
import os
import re

import calculators

ORIGIN = "https://medicaltoolkit.app"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "site", "topics")

CALC_GROUPS = [
    ("Kidney and electrolytes", ["eGFR (CKD-EPI 2021)", "Creatinine clearance (Cockcroft-Gault)", "FENa",
                                 "Corrected calcium", "Corrected sodium", "Anion gap",
                                 "Serum osmolality and osmolar gap", "Free water deficit", "Winter's formula"]),
    ("Pediatrics", ["Maintenance IV fluids (4-2-1)", "Dose by weight", "Pediatric emergency estimates", "APGAR"]),
    ("Cardiology", ["CHA₂DS₂-VASc", "HAS-BLED", "QTc", "HEART score", "TIMI (UA/NSTEMI)", "LDL (Friedewald)",
                    "Mean arterial pressure"]),
    ("Lungs and critical care", ["Wells (PE)", "PERC", "Wells (DVT)", "CURB-65", "qSOFA", "SIRS", "NEWS2",
                                 "A-a gradient", "Centor (McIsaac)", "Light's criteria"]),
    ("Emergency", ["Glasgow Coma Scale", "Parkland formula", "IV infusion rate", "Alvarado"]),
    ("Liver and GI", ["MELD", "Child-Pugh", "FIB-4", "Glasgow-Blatchford", "BISAP"]),
    ("Neurology", ["ABCD²", "NIHSS"]),
    ("Obstetrics", ["Due date", "Bishop score"]),
    ("Hematology", ["Absolute neutrophil count", "4Ts (HIT)"]),
    ("Endocrine", ["Steroid dose conversion", "HOMA-IR"]),
    ("Psychiatry", ["PHQ-9", "GAD-7", "AUDIT-C", "CAGE"]),
    ("Body and dosing", ["BMI and BSA", "Ideal and adjusted body weight"]),
]
assert sum(len(n) for _, n in CALC_GROUPS) == 53

_calc_html = "".join(f"<h3>{html.escape(g)}</h3><p>{html.escape(', '.join(n))}.</p>" for g, n in CALC_GROUPS)

TOPICS = [
    {
        "slug": "drug-interaction-checker",
        "short": "Drug interaction checker",
        "title": "Drug Interaction Checker: up to 15 drugs, graded by severity",
        "desc": "Check up to 15 medicines at once. Every pair is checked against FDA prescribing-label text and graded "
                "from contraindicated to minor, with what to do and the source. Free to try.",
        "img": "toolkit-drugs", "alt": "A drug interaction check in Medical Toolkit",
        "h1": "Drug interaction checker",
        "lead": "Type the medicines a patient takes, up to 15 at once, and see every interaction between them, graded "
                "by severity, with what it means, what to do about it and where it comes from.",
        "body": """
<h2>How it works</h2>
<ol>
  <li>Add the drugs by name: brand or generic names both work.</li>
  <li>Every pair is checked. Each interaction found is graded <b>contraindicated</b>, <b>major</b>,
    <b>moderate</b> or <b>minor</b>, with the label warning, what to do about it and its source.</li>
  <li>Each drug's own warnings are listed too: alcohol, food such as grapefruit, effects on lab tests, pregnancy and
    breastfeeding.</li>
</ol>
<h2>Where the results come from</h2>
<p>Results are assembled from the text of FDA prescribing labels (the Drug Interactions, Contraindications and Boxed
Warning sections). The check is a fixed lookup, not an AI guess, so the same drugs always give the same result. You can
also ask a question about a single drug, and the answer is taken from that drug's label.</p>
<h2>Its limits</h2>
<p>A label only lists what the manufacturer reported, so “no interaction found” does not prove two drugs are safe
together. Use it as a quick, sourced check alongside your own judgement and your local references.</p>
""",
        "faq": [
            ("How many drugs can I check at once?", "Up to 15. Every pair among them is checked."),
            ("Is it free?", "Yes. Interaction checks are free and unlimited, with or without a plan, and you don't need to sign up."),
            ("Does it use AI?", "The interaction check itself doesn't: it is a fixed lookup in label text, so it "
             "gives the same answer every time. Questions about a single drug's label are answered by AI from that "
             "label."),
        ],
    },
    {
        "slug": "clinical-calculators",
        "short": "53 clinical calculators",
        "title": "53 Clinical Calculators with interpretation: eGFR, CHA₂DS₂-VASc, CURB-65, MELD",
        "desc": "53 medical calculators and scores in one app: eGFR, creatinine clearance, CHA₂DS₂-VASc, HAS-BLED, "
                "Wells, CURB-65, NEWS2, MELD, Child-Pugh, GCS, Parkland and more, each with what the result means.",
        "img": "toolkit-calculators", "alt": "Clinical calculators in Medical Toolkit",
        "h1": "Clinical calculators",
        "lead": "53 medical calculators and scores in one place. Enter the values and you get the result, what it means "
                "and the reference it comes from.",
        "body": """
<h2>What each calculator gives you</h2>
<ul>
  <li><b>The result</b>, with the units you entered converted where needed.</li>
  <li><b>What it means</b>: the risk group or band the result falls in, in plain words.</li>
  <li><b>The reference</b> the formula or score comes from, so you can check it.</li>
</ul>
<h2>All 53 calculators</h2>
""" + _calc_html + """
<h2>Popular calculators, explained</h2>
<ul class="topic-more">{calc_links}</ul>
<h2>Its limits</h2>
<p>Scores support a decision; they don't make it. Check that the score fits your patient (many are validated only in
certain groups) and use your clinical judgement.</p>
""",
        "faq": [
            ("Do the calculators use AI credits?", "No. The calculators are worked out by fixed formulas."),
            ("Do the calculators work without internet?", "Yes, on the website and the home-screen app. Open the app once "
             "while you are connected; after that all 53 calculators also open with no connection. Inside Telegram you "
             "need a connection to open the app."),
            ("Which eGFR formula is used?", "CKD-EPI 2021, the race-free equation. Creatinine clearance uses "
             "Cockcroft-Gault."),
            ("Can I use it on my phone on the ward?", "Yes. It works in any browser, can be added to your home screen "
             "like an app, and also works inside Telegram."),
        ],
    },
    {
        "slug": "renal-dose-adjustment",
        "short": "Renal dosing and Beers checks",
        "title": "Renal Dose Adjustment and Beers Criteria checks for each patient's drug list",
        "desc": "Keep a drug list per patient and have it checked for interactions, kidney dosing from creatinine "
                "clearance (Cockcroft-Gault), liver warnings, pregnancy, allergies and the AGS Beers Criteria 2023.",
        "img": "toolkit-patients", "alt": "A patient's drug list in Medical Toolkit",
        "h1": "Renal dose adjustment and medication review",
        "lead": "Keep a medication list for each patient. The app checks it for kidney dosing, interactions and risks "
                "for older adults, and shows you each warning with its source.",
        "body": """
<h2>How it works</h2>
<ol>
  <li>Create a patient with a label you will recognise (a bed number or initials, never a name), and add age, sex,
    weight and serum creatinine if you have them.</li>
  <li>Add the medicines, up to 15.</li>
  <li>The list is checked straight away, and checked again whenever you change it.</li>
</ol>
<h2>What is checked</h2>
<ul>
  <li><b>Kidney function.</b> Creatinine clearance by Cockcroft-Gault when the weight is known, and eGFR
    otherwise. The app's drug reference advice for that level of kidney function is shown next to it.</li>
  <li><b>Interactions</b> between every pair on the list, graded by severity.</li>
  <li><b>Liver disease, pregnancy and allergies</b>, from the patient's details and the app's drug data.</li>
  <li><b>Older adults</b>: drugs to avoid in people aged 65 and over, from the AGS Beers Criteria 2023.</li>
  <li><b>Drug-disease rules</b>, such as NSAIDs in heart failure or kidney disease.</li>
</ul>
<p>On request, an <b>AI review</b> reads each dose against the drug reference for the patient's kidney function and
gives you the points to look at. It uses one question from your allowance.</p>
<h2>Its limits</h2>
<p>The checks show what the app's drug data and the Beers Criteria say; they don't know everything about your patient. The
prescriber decides.</p>
""",
        "faq": [
            ("Which formula is used for kidney dosing?", "Cockcroft-Gault creatinine clearance when the weight is "
             "known, since drug labels are usually written with it. Without a weight, eGFR (CKD-EPI 2021) is used."),
            ("Should I enter patient names?", "No. Use a label you will recognise, such as a bed number or initials."),
            ("Does the automatic check use credits?", "No. The automatic checks are free; only the AI review uses a "
             "question from your allowance."),
        ],
    },
    {
        "slug": "ask-medical-textbooks-ai",
        "short": "Ask your medical textbooks",
        "title": "Ask your medical textbooks: AI answers cited to the book and page",
        "desc": "Upload your medical PDFs and ask them questions in plain words. Answers are written only from your "
                "books, with the book and page for every statement. If the books don't cover it, it says so.",
        "img": "toolkit-ask", "alt": "Ask AI answering from medical books with citations",
        "h1": "Ask your medical textbooks, with the page cited",
        "lead": "Put your medical books on your shelf and ask them questions in plain words. The answer is written "
                "only from your books, and every statement is cited with the book and the page.",
        "body": """
<h2>How it works</h2>
<ol>
  <li>Upload your own medical PDFs, or, with a plan, use the ready-made specialty books.</li>
  <li>Pick the book or books to search, and ask your question.</li>
  <li>The app finds the passages that answer it and writes the answer from them only, citing the book and page.</li>
  <li>Tap a citation to see the passage, so you can check it yourself.</li>
</ol>
<h2>Why it is different from a general chatbot</h2>
<p>A general chatbot answers from whatever it learned, and you can't see where a statement came from. Here the answer
comes from the books you chose, and each statement shows its page. If your books don't cover the question, the app
tells you instead of guessing.</p>
<h2>Its limits</h2>
<p>An answer is only as good and as current as the books behind it. For patient care, check the passage and use your
clinical judgement.</p>
""",
        "faq": [
            ("Can I ask several books at once?", "Yes, on the Pro and Max plans. Basic asks one book at a time."),
            ("Which books can I upload?", "Medical books in PDF that you have the right to use. The number of books "
             "depends on your plan: 5 on Basic, 30 on Pro and unlimited on Max."),
            ("Is it free?", "Yes, to try: for the first 3 days you can upload up to 5 of your own books and ask "
             "them, with 50 AI credits and no sign-up. After that, asking books needs a plan, which also includes "
             "the specialty books."),
        ],
    },
    {
        "slug": "medical-flashcards-anki",
        "short": "Flashcards and Anki export",
        "title": "Medical flashcards from your textbook, with spaced repetition and Anki export",
        "desc": "Turn chapters or pages of your medical books into flashcards, review them with spaced repetition "
                "(Again, Hard, Good, Easy) and export them to Anki. Also summaries and quizzes from the same chapters.",
        "img": "toolkit-flashcards", "alt": "Flashcards made from a chapter in Medical Toolkit",
        "h1": "Medical flashcards from your own books",
        "lead": "Turn a chapter or a range of pages into flashcards, review them with spaced repetition, and take them "
                "to Anki if you use it.",
        "body": """
<h2>How it works</h2>
<ol>
  <li>Open a book on your shelf and choose a chapter or a range of pages.</li>
  <li>The app writes flashcards from that text.</li>
  <li>Review them and rate each one <b>Again</b>, <b>Hard</b>, <b>Good</b> or <b>Easy</b>. The app brings each
    card back when it is due, using the SM-2 spaced-repetition method that Anki is built on.</li>
  <li>Export the deck to Anki, on any plan.</li>
</ol>
<h2>Summaries and quizzes from the same chapter</h2>
<p>From the same chapters you can make a <b>summary</b> of the key points, management steps and pitfalls, and a
<b>quiz</b> of multiple-choice questions at the difficulty you choose, each answer with its explanation. Your quiz
results are kept, so you can see what to go back to.</p>
""",
        "faq": [
            ("Can I export to Anki?", "Yes, on every plan and in the free trial."),
            ("Do flashcards use credits?", "Making flashcards, summaries and quizzes uses AI credits from your plan. "
             "Reviewing your cards doesn't."),
            ("Can I try it free?", "Yes: 3 days of Basic with 50 AI credits, no payment and no sign-up."),
        ],
    },
    {
        "slug": "medical-case-practice",
        "short": "Virtual patient cases",
        "title": "Virtual patient cases for clinical practice, with scored feedback",
        "desc": "Practise clinical reasoning on virtual patients: take the history, examine, order tests, give your "
                "diagnosis and plan, then get scored feedback and learning points based on your chosen chapter.",
        "img": "toolkit-cases", "alt": "A virtual patient case in Medical Toolkit",
        "h1": "Virtual patient case practice",
        "lead": "Practise the way you work on the ward: a virtual patient arrives, and you take the history, examine, "
                "order tests and decide. Then you see how you did.",
        "body": """
<h2>How it works</h2>
<ol>
  <li>Choose a chapter from one of your books. The case is built on it.</li>
  <li>Take the history by asking questions, examine the patient and order the tests you want.</li>
  <li>Give your diagnosis and your management plan.</li>
  <li>Get scored feedback: what you did well, what you missed and the learning points, tied to the chapter.</li>
</ol>
<h2>Who it is for</h2>
<p>Medical students preparing for clinical exams and OSCEs, and junior doctors who want to rehearse a presentation
before they meet it for real.</p>
""",
        "faq": [
            ("How many cases can I do?", "1 a day on Basic, 3 on Pro and 5 on Max."),
            ("Is the case based on my books?", "Yes. You choose the chapter, and the case and its feedback are built "
             "on it."),
            ("Can I try it free?", "Yes: the 3-day free trial includes a case, with no payment and no sign-up."),
        ],
    },
]

# One page per popular calculator (owner, 22 Dec 2026: people search for them by name). The items, points, cut-offs, notes
# and reference come from calculators.py itself, and the example is worked out by it. `bands`: what each result means, for
# the calculators whose cut-offs are in code; `example`: the values of the worked example (checks: the ticked keys).
CALC_PAGES = [
    {"slug": "curb-65-calculator", "id": "curb65", "name": "CURB-65", "example": {"u": True, "age": True},
     "use": "CURB-65 grades how severe a community-acquired pneumonia is, to help decide between treatment at home, "
            "admission and intensive care."},
    {"slug": "cha2ds2-vasc-calculator", "id": "cha2ds2vasc", "name": "CHA₂DS₂-VASc",
     "example": {"age": 72, "sex": 1, "htn": True, "dm": True},
     "use": "CHA₂DS₂-VASc estimates the risk of stroke in atrial fibrillation, to help decide on anticoagulation.",
     "num": {"age": [("Age 65 to 74", 1), ("Age 75 or older", 2)], "sex": [("Female sex", 1)]},
     "bands": [("0 in men, 1 in women", "Low risk: anticoagulation is not recommended"),
               ("1 in men, 2 in women", "Intermediate: anticoagulation should be considered"),
               ("2 or more in men, 3 or more in women", "Anticoagulation is recommended")]},
    {"slug": "has-bled-calculator", "id": "hasbled", "name": "HAS-BLED", "example": {"h": True, "e": True, "d1": True},
     "use": "HAS-BLED estimates the bleeding risk of a patient on anticoagulation for atrial fibrillation, and points to "
            "what can be corrected."},
    {"slug": "heart-score-calculator", "id": "heart", "name": "HEART score",
     "example": {"h": 1, "e": 0, "a": 1, "r": 1, "t": 0},
     "use": "The HEART score estimates the risk of a major cardiac event in a patient with chest pain in the emergency "
            "department."},
    {"slug": "wells-score-pe-calculator", "id": "wells_pe", "name": "Wells score for PE",
     "example": {"hr": True, "prior": True},
     "use": "The Wells score gives the probability of a pulmonary embolism before testing, to choose between a D-dimer and "
            "imaging.",
     "bands": [("4 or less", "PE unlikely: a negative D-dimer rules it out"),
               ("More than 4", "PE likely: go to CT pulmonary angiography")]},
    {"slug": "wells-score-dvt-calculator", "id": "wells_dvt", "name": "Wells score for DVT",
     "example": {"leg": True, "calf": True, "tender": True},
     "use": "The Wells score gives the probability of a deep vein thrombosis before testing, to choose between a D-dimer and "
            "ultrasound.",
     "bands": [("1 or less", "DVT unlikely: a negative D-dimer rules it out"),
               ("2 or more", "DVT likely: compression ultrasound")]},
    {"slug": "glasgow-coma-scale-calculator", "id": "gcs", "name": "Glasgow Coma Scale", "example": {"e": 1, "v": 1, "m": 0},
     "use": "The Glasgow Coma Scale describes a patient's level of consciousness from the best eye, verbal and motor "
            "response.",
     "bands": [("13 to 15", "Mild brain injury"), ("9 to 12", "Moderate brain injury"),
               ("3 to 8", "Severe brain injury: airway protection is usually needed")]},
    {"slug": "alvarado-score-calculator", "id": "alvarado", "name": "Alvarado score",
     "example": {"migr": True, "nausea": True, "tender": True, "wbc": True},
     "use": "The Alvarado score estimates how likely acute appendicitis is in a patient with abdominal pain."},
    {"slug": "child-pugh-score-calculator", "id": "child_pugh", "name": "Child-Pugh score",
     "example": {"bili": 2.5, "alb": 3.0, "inr": 1.5, "ascites": 1, "enc": 0},
     "use": "The Child-Pugh score grades the severity of cirrhosis. Many drug labels give liver dose adjustments by its "
            "class.",
     "num": {"bili": [("Bilirubin below 2 mg/dL", 1), ("Bilirubin 2 to 3 mg/dL", 2), ("Bilirubin above 3 mg/dL", 3)],
             "alb": [("Albumin above 3.5 g/dL", 1), ("Albumin 2.8 to 3.5 g/dL", 2), ("Albumin below 2.8 g/dL", 3)],
             "inr": [("INR below 1.7", 1), ("INR 1.7 to 2.3", 2), ("INR above 2.3", 3)]},
     "bands": [("5 to 6", "Class A: well compensated; 1-year survival about 100%"),
               ("7 to 9", "Class B: significant functional compromise; 1-year survival about 80%"),
               ("10 to 15", "Class C: decompensated; 1-year survival about 45%")]},
    {"slug": "centor-score-calculator", "id": "centor", "name": "Centor score (McIsaac)",
     "example": {"exudate": True, "fever": True, "cough": True, "age": 1},
     "use": "The Centor score with the McIsaac age adjustment estimates how likely a sore throat is streptococcal, to decide "
            "on testing and antibiotics."},
    {"slug": "phq-9-calculator", "id": "phq9", "name": "PHQ-9",
     "example": {"q1": 2, "q2": 2, "q3": 1, "q4": 2, "q5": 1, "q6": 1, "q7": 1, "q8": 0, "q9": 0},
     "use": "The PHQ-9 screens for depression and grades its severity from nine questions about the last 2 weeks.",
     "bands": [("0 to 4", "Minimal depression"), ("5 to 9", "Mild depression"), ("10 to 14", "Moderate depression"),
               ("15 to 19", "Moderately severe depression"), ("20 to 27", "Severe depression")],
     "extra": "If question 9 (thoughts of death or self-harm) is positive, assess suicide risk now, whatever the total."},
    {"slug": "gad-7-calculator", "id": "gad7", "name": "GAD-7",
     "example": {"q1": 2, "q2": 2, "q3": 2, "q4": 1, "q5": 1, "q6": 1, "q7": 1},
     "use": "The GAD-7 screens for anxiety and grades its severity from seven questions about the last 2 weeks."},
]


def _pts(n):
    n = int(n) if float(n).is_integer() else n
    return f"−{abs(n)}" if n < 0 else str(n)


def _calc_rows(p):
    """[(item, points)] of a calculator, from its inputs."""
    rows, inputs = [], calculators.CALCS[p["id"]]["inputs"]
    scales = [i["options"] for i in inputs if i["type"] == "choice"]
    same = len(scales) == len(inputs) and all(s == scales[0] for s in scales)     # a questionnaire: one answer scale
    for i in inputs:
        if i["key"] in p.get("num", {}):
            rows += p["num"][i["key"]]
        elif i["type"] == "check":
            rows.append((i["label"], i["points"]))
        elif same:
            rows.append((i["label"], f"{scales[0][0][1]} to {scales[0][-1][1]}"))
        elif i["type"] == "choice":
            rows += [(f"{i['label']}: {o[0]}", o[1]) for o in i["options"]]
        else:
            raise ValueError(f"{p['id']}: no points given for {i['key']}")
    return rows, (scales[0] if same else None)


def _calc_bands(p):
    """[(range, meaning)]: the page's own, or the calculator's cut-offs."""
    if p.get("bands"):
        return p["bands"]
    c = calculators.CALCS[p["id"]]
    low = sum(min(0, i["points"]) if i["type"] == "check" else min(o[1] for o in i["options"]) for i in c["inputs"])
    out = []
    for top, text, _tone in c["bands"]:
        out.append((f"{_pts(low)} to {_pts(top)}" if low != top else _pts(top), re.sub(r" \(\d+-\d+\)$", "", text)))
        low = top + 1
    return out


def _calc_example(p):
    given, parts = p["example"], []
    for i in calculators.CALCS[p["id"]]["inputs"]:
        v = given.get(i["key"])
        if i["type"] == "check":
            if v:
                parts.append(i["label"])
        elif i["type"] == "choice":
            parts.append(f"{i['label']}: {i['options'][v][0]}")
        else:
            unit = i["units"][0][0] if i.get("units") else i.get("unit") or ""
            parts.append(f"{i['label']}: {v} {unit}".strip())
    r = calculators.compute(p["id"], given)
    return parts, r["results"][0], r["interpretation"]


def _calc_topic(p):
    c = calculators.CALCS[p["id"]]
    e = html.escape
    rows, scale = _calc_rows(p)
    parts, first, meaning = _calc_example(p)
    notes = ([p["extra"]] if p.get("extra") else []) + (c.get("notes") or [])
    items = "".join(f"<tr><td>{e(str(a))}</td><td>{e(b) if isinstance(b, str) else _pts(b)}</td></tr>" for a, b in rows)
    bands = "".join(f"<tr><td>{e(a)}</td><td>{e(b)}</td></tr>" for a, b in _calc_bands(p))
    body = (f"<h2>How it is scored</h2>\n"
            + (f"<p>Each question is answered: {e(', '.join(f'{o[0].lower()} ({o[1]})' for o in scale))}.</p>\n" if scale else "")
            + f'<table class="calc-t"><thead><tr><th>Item</th><th>Points</th></tr></thead><tbody>{items}</tbody></table>\n'
            f'<h2>What the result means</h2>\n<table class="calc-t"><thead><tr><th>Score</th><th>Meaning</th></tr></thead>'
            f"<tbody>{bands}</tbody></table>\n"
            + "".join(f"<p>{e(n)}</p>\n" for n in notes)
            + f"<h2>Example</h2>\n<ul>{''.join(f'<li>{e(x)}</li>' for x in parts)}</ul>\n"
            f"<p><b>Result: {e(first[1])}.</b> {e(meaning)}.</p>\n"
            f"<h2>Reference</h2>\n<p>{e(c['ref'])}</p>\n"
            "<p>A score supports a decision and doesn't make it. Check that it fits your patient and use your clinical "
            "judgement.</p>")
    return {"slug": p["slug"], "short": p["name"], "title": f"{p['name']} calculator: points, cut-offs and an example",
            "desc": f"{p['name']}: {c['about'].split('. Over')[0].rstrip('.')}. The points for each item, what the score means, a worked example "
                    "and the reference. Free to use in the app.",
            "img": "toolkit-calculators", "alt": "Clinical calculators in Medical Toolkit",
            "h1": f"{p['name']} calculator", "lead": p["use"], "body": body, "calc": p["id"],
            "faq": [("Is the calculator free?", "Yes. All 53 calculators are free to use, with no payment and no sign-up."),
                    ("Does it use AI?", "No. The result is worked out by a fixed formula, so the same values always give the "
                     "same result.")]}


PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<script src="/site/landing.js?v=8"></script>
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · Medical Toolkit</title>
<meta name="description" content="{desc}">
<link rel="canonical" href="{url}">
<meta property="og:type" content="article">
<meta property="og:site_name" content="Medical Toolkit">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{desc}">
<meta property="og:url" content="{url}">
<meta property="og:image" content="{origin}/site/img/og.png">
<meta name="twitter:card" content="summary_large_image">
<meta name="theme-color" content="#1f5f93">
<link rel="icon" type="image/png" href="/webapp/favicon.png">
<link rel="stylesheet" href="/site/landing.css?v=18">
<script type="application/ld+json">{faq_ld}</script>
</head>
<body>
<header class="top">
  <div class="wrap top-in">
    <a class="brand" href="/" aria-label="Medical Toolkit, home"><img src="/site/img/mark.png" alt="" width="36" height="36"><span>Medical Toolkit</span></a>
    <nav class="nav" id="site-nav" aria-label="Pages">
      <a href="/how-it-works">How it works</a><a href="/how-to-download">How to download</a><a href="/plans">Plans</a><a href="/guides">Guides</a><a href="/faq">FAQ</a>
    </nav>
    <div class="top-cta">
      <a class="btn btn-ghost" href="/webapp/?login=1">Log in</a>
      <a class="btn btn-main" href="/webapp/">Try the app</a>
    </div>
    <button class="menu-btn" type="button" aria-expanded="false" aria-controls="site-nav" aria-label="Menu"><span aria-hidden="true">☰</span></button>
  </div>
</header>

<main id="main" class="legal topic">
<div class="wrap narrow">
<p class="crumb"><a href="/">Medical Toolkit</a> › {short}</p>
<div class="topic-head">
  <div>
    <h1>{h1}</h1>
    <p class="lead">{lead}</p>
    <p><a class="btn btn-main btn-lg" href="{cta_url}">{cta}</a></p>
    <p class="muted">No payment, no sign-up.</p>
  </div>
  <figure class="phone"><img src="/site/img/{img}.webp?v=3" width="780" height="1688" decoding="async" alt="{alt}"></figure>
</div>
{body}
<h2>FAQ</h2>
{faq}
<div class="topic-end">
  <h2>Try it with your own books</h2>
  <p>Medical Toolkit puts your books, an AI that answers from them, study tools and clinical checks in one app.
  3 days of Basic free.</p>
  <a class="btn btn-gold btn-lg" href="/webapp/">Try the app</a>
</div>
<h2>{more_h}</h2>
<ul class="topic-more">{more}</ul>
</div>
</main>

<footer class="foot">
  <div class="wrap foot-in">
    <p><b>Medical Toolkit</b> · a study and reference tool for medical students and doctors. It does not replace
    clinical judgement.</p>
    <p><a href="/">Home</a> · <a href="/webapp/">Open the app</a> · <a href="https://t.me/medical_toolkit" rel="noopener">Telegram channel</a> · <a href="/privacy">Privacy</a> · <a href="/terms">Terms</a></p>
  </div>
</footer>
</body>
</html>
"""


def build():
    os.makedirs(OUT, exist_ok=True)
    calc_topics = [_calc_topic(p) for p in CALC_PAGES]
    for t in TOPICS + calc_topics:
        calc = t.get("calc")
        url = f"{ORIGIN}/{t['slug']}"
        faq_ld = json.dumps({"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
            {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in t["faq"]]},
            ensure_ascii=False).replace("</", "<\\/")
        faq = "\n".join(f"<details><summary>{html.escape(q)}</summary><p>{html.escape(a)}</p></details>"
                        for q, a in t["faq"])
        more = "".join(f'<li><a href="/{o["slug"]}">{html.escape(o["short"])}</a></li>'
                       for o in (calc_topics if calc else TOPICS) if o is not t)
        if calc:
            more += '<li><a href="/clinical-calculators">All 53 calculators</a></li>'
        page = PAGE.format(title=html.escape(t["title"]), desc=html.escape(t["desc"]), url=url, origin=ORIGIN,
                           faq_ld=faq_ld, short=html.escape(t["short"]), h1=html.escape(t["h1"]),
                           lead=html.escape(t["lead"]), img=t["img"], alt=html.escape(t["alt"]),
                           body=t["body"].strip().replace("{calc_links}", "".join(
                               f'<li><a href="/{c["slug"]}">{html.escape(c["short"])}</a></li>' for c in calc_topics)), faq=faq, more=more,
                           cta_url=f"/webapp/?calc={calc}" if calc else "/webapp/",
                           cta=f"Open the {html.escape(t['short'])} calculator" if calc else "Try it free for 3 days",
                           more_h="More calculators" if calc else "More guides")
        with open(os.path.join(OUT, t["slug"] + ".html"), "w", encoding="utf-8") as f:
            f.write(page)
    return [t["slug"] for t in TOPICS + calc_topics]


if __name__ == "__main__":
    print("\n".join(build()))
