"""Builds the topic pages of medicaltoolkit.app (owner, 21 Dec 2026): one page per search people make, each
explaining the topic and how the app does it, ending with Try the app. Information only, no working features.

Run `python3 build_topics.py` after editing TOPICS; it writes site/topics/<slug>.html.
Every fact here must match the app (calculators.py, interaction_db.py, patients.py, plans)."""
import html
import json
import os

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
            ("Is it free?", "Yes, to try: for the first 3 days checks are free and unlimited. After that, guests get 3 interaction "
             "checks a week for free, and plans include more."),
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
<h2>Its limits</h2>
<p>Scores support a decision; they don't make it. Check that the score fits your patient (many are validated only in
certain groups) and use your clinical judgement.</p>
""",
        "faq": [
            ("Do the calculators use AI credits?", "No. The calculators are worked out by fixed formulas."),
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
    otherwise. Each drug's label sentences about kidney impairment are shown next to it.</li>
  <li><b>Interactions</b> between every pair on the list, graded by severity.</li>
  <li><b>Liver disease, pregnancy and allergies</b>, from the patient's details and the drug labels.</li>
  <li><b>Older adults</b>: drugs to avoid in people aged 65 and over, from the AGS Beers Criteria 2023.</li>
  <li><b>Drug-disease rules</b>, such as NSAIDs in heart failure or kidney disease.</li>
</ul>
<p>On request, an <b>AI review</b> reads each dose against the label for the patient's kidney function and
gives you the points to look at. It uses one question from your allowance.</p>
<h2>Its limits</h2>
<p>The checks show what the labels and the Beers Criteria say; they don't know everything about your patient. The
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
  <li>Upload your own medical PDFs, or, with a plan, open the ready-made specialty books.</li>
  <li>Pick the book or books to search, and ask your question.</li>
  <li>The app finds the passages that answer it and writes the answer from them only, citing the book and page.</li>
  <li>Tap a citation to open the passage, so you can check it yourself.</li>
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
             "them, with 50 AI credits and no sign-up. After that, asking books needs a plan, which also opens "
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
  <li>On Pro and Max, export the deck to Anki.</li>
</ol>
<h2>Summaries and quizzes from the same chapter</h2>
<p>From the same chapters you can make a <b>summary</b> of the key points, management steps and pitfalls, and a
<b>quiz</b> of multiple-choice questions at the difficulty you choose, each answer with its explanation. Your quiz
results are kept, so you can see what to go back to.</p>
""",
        "faq": [
            ("Can I export to Anki?", "Yes, on the Pro and Max plans."),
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

PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<script src="/site/landing.js?v=3"></script>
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
<link rel="stylesheet" href="/site/landing.css?v=7">
<script type="application/ld+json">{faq_ld}</script>
</head>
<body>
<header class="top">
  <div class="wrap top-in">
    <a class="brand" href="/" aria-label="Medical Toolkit, home"><img src="/site/img/mark.png" alt="" width="36" height="36"><span>Medical Toolkit</span></a>
    <nav class="nav" id="site-nav" aria-label="Pages">
      <a href="/features">Features</a><a href="/how-to-download">How to download</a><a href="/plans">Plans</a><a href="/guides">Guides</a><a href="/faq">FAQ</a>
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
    <p><a class="btn btn-main btn-lg" href="/webapp/">Try it free for 3 days</a></p>
    <p class="muted">No payment, no sign-up.</p>
  </div>
  <figure class="phone"><img src="/site/img/{img}.webp" width="780" height="1688" decoding="async" alt="{alt}"></figure>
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
<h2>More guides</h2>
<ul class="topic-more">{more}</ul>
</div>
</main>

<footer class="foot">
  <div class="wrap foot-in">
    <p><b>Medical Toolkit</b> · a study and reference tool for medical students and doctors. It does not replace
    clinical judgement.</p>
    <p><a href="/">Home</a> · <a href="/webapp/">Open the app</a> · <a href="/privacy">Privacy</a> · <a href="/terms">Terms</a></p>
  </div>
</footer>
</body>
</html>
"""


def build():
    os.makedirs(OUT, exist_ok=True)
    for t in TOPICS:
        url = f"{ORIGIN}/{t['slug']}"
        faq_ld = json.dumps({"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
            {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in t["faq"]]},
            ensure_ascii=False).replace("</", "<\\/")
        faq = "\n".join(f"<details><summary>{html.escape(q)}</summary><p>{html.escape(a)}</p></details>"
                        for q, a in t["faq"])
        more = "".join(f'<li><a href="/{o["slug"]}">{html.escape(o["short"])}</a></li>'
                       for o in TOPICS if o is not t)
        page = PAGE.format(title=html.escape(t["title"]), desc=html.escape(t["desc"]), url=url, origin=ORIGIN,
                           faq_ld=faq_ld, short=html.escape(t["short"]), h1=html.escape(t["h1"]),
                           lead=html.escape(t["lead"]), img=t["img"], alt=html.escape(t["alt"]),
                           body=t["body"].strip(), faq=faq, more=more)
        with open(os.path.join(OUT, t["slug"] + ".html"), "w", encoding="utf-8") as f:
            f.write(page)
    return [t["slug"] for t in TOPICS]


if __name__ == "__main__":
    print("\n".join(build()))
