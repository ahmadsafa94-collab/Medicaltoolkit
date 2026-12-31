"""Builds "How it works" on medicaltoolkit.app (owner, 28 Dec 2026): /how-it-works lists the categories, and each has its
own page, /how-it-works/<slug>, with its video (site/videos/<slug>.mp4) and its steps, each with a screenshot.

Run `python3 build_howto.py` after editing CATS; it writes site/pages/how-it-works.html and site/how/<slug>.html, with the
header and footer of site/pages/guides.html. `python3 build_howto.py --pictures` also takes the screenshots again: the
frame of the video at the second given with each step."""
import html
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SITE = os.path.join(HERE, "site")
ORIGIN = "https://medicaltoolkit.app"
BETA = ' <span class="beta">Beta</span>'

# (group, [slug, icon, name, the card's line, the page's title, its introduction, video length, more to read, [(step, text, second)]])
CATS = [
    ("Start here", [
        ("getting-started", "👋", "Getting started", "Your first minute in the app", "How to get started",
         "Open the app, start your free trial and pick what you want to do first.", "0:44", None, [
             ("Open the app and tap “Start free”", "Go to medicaltoolkit.app and tap Try the app. You get 3 days of Basic: no payment, no sign-up.", 4.2),
             ("Pick what you want to do first", "Ask a sample book, upload your own, check two drugs or use a calculator.", 11.2),
             ("Find everything in the bottom bar", "Ask, Shelf, Drugs, Patients and Calculators are always one tap away.", 16),
             ("Bought a plan? Log in", "Tap Log in at the top and enter your username and password.", 26.8),
             ("See your plan and credits", "Tap your name to see how long your plan lasts and what is left this month.", 38)]),
        ("add-your-book", "📚", "Add your book", "Put your own PDFs on the shelf", "How to add your own book",
         "With a plan, or during your free trial, your own medical PDFs go on your shelf and stay there on every device.", "0:38", None, [
             ("Tap + on the Shelf and choose a PDF", "Check the title, then tap Upload.", 8.5),
             ("The book opens with its study tools", "Read, summarize, ask, make a quiz or flashcards, or practise a case.", 16.5),
             ("Divide it into chapters", "The app finds the chapters for you, so you can work on one at a time.", 22),
             ("Find it on your Shelf", "It stays there, on any device you log in from.", 34)]),
    ]),
    ("Read your books", [
        ("pdf-reader", "📖", "PDF reader", "Read, zoom, search and jump to a chapter", "How to read your books in the app",
         "Open a book where you left off, find any word in it, and read it comfortably on a small screen.", "0:59", None, [
             ("Open your book and tap “Read the book”", "Turn pages with the arrows at the top.", 8),
             ("Jump to a chapter", "Tap Chapters and pick one, or tap Go to and type a page number.", 15.4),
             ("Zoom in", "The text wraps to fit your screen, so you never scroll sideways.", 28),
             ("Search the whole book", "Type a word and tap Find, then tap a result to open that page.", 36.8),
             ("Read at night", "Tap Night for a dark page, or go full screen to see only the page.", 47.5)]),
        ("highlights-notes", "🖍️", "Highlights and notes", "Mark it once, find it again", "How to highlight and take notes",
         "Mark what matters while you read. It is all there the next time you open the book.", "0:44", None, [
             ("Tap the highlighter, then drag over the text", "Choose one of four colours first.", 10),
             ("Tap a highlight to change it", "Give it another colour, copy the text or remove it.", 21),
             ("Bookmark the page", "Tap Bookmark to find the page again quickly.", 28),
             ("Write a note", "Tap Notes, type your note and save it on the page.", 33),
             ("Come back to it later", "Your highlights, bookmarks and notes are kept with the book.", 40)]),
    ]),
    ("Study", [
        ("ask-your-books", "💬", "Ask AI", "Answers from your books, with the page", "How to ask your books a question",
         "The answer is written only from the books you choose, and every statement shows the page it came from, so you can check it yourself.", "0:47",
         ("/ask-medical-textbooks-ai", "More about Ask AI"), [
             ("Choose your books", "Open Ask, tap My books or Specialty books, and tick the ones to search.", 9.4),
             ("Type your question", "Ask in your own words, then tap Ask.", 16.8),
             ("Read the answer", "It comes from the book, with a number after each statement.", 23),
             ("Tap a number to see the source", "You get the exact passage, the book and the page.", 32.5),
             ("Ask a follow-up", "Continue the same topic, start a new one, or save the answer as a PDF.", 39.4)]),
        ("summaries", "📝", "Summaries", "A chapter in one minute", "How to summarize a chapter",
         "Turn a chapter, a range of pages or a whole book (up to 200 pages) into its key points.", "0:37", None, [
             ("Open a book and tap Summarize", "Your own book, or a specialty book with a plan.", 5.3),
             ("Choose a chapter", "Or type the pages you want, then tap Summarize.", 9),
             ("Read the key points", "The essentials of the chapter, ready to revise.", 17),
             ("Save it", "Export it as a PDF, or come back to it later.", 31)]),
        ("quizzes", "❓", "Quizzes", "Test yourself on what you read", "How to make a quiz from a book",
         "Multiple-choice questions from the chapters you choose, each with an explanation.", "0:46", None, [
             ("Open a book and tap “Create a quiz”", "Your own book, or a specialty book with a plan.", 5.4),
             ("Pick the chapters", "Tick the ones you want to be tested on.", 11.3),
             ("Set the difficulty and number", "Easy, medium or difficult, up to 30 questions. Then tap Generate quiz.", 16),
             ("Tap your answer", "You see at once if it is right, and why.", 24),
             ("Learn from the wrong ones", "The right answer is shown with an explanation from the book.", 32.2),
             ("See your score", "End the test to get your result. It is kept in your quiz history.", 42.9)]),
        ("flashcards", "🗂️", "Flashcards", "Remember it with spaced repetition", "How to make flashcards from a book",
         "Turn chapters into cards. The app brings each card back when you are due to review it.", "0:47",
         ("/medical-flashcards-anki", "More about flashcards and Anki"), [
             ("Open a book and tap Flashcards", "Your own book, or a specialty book with a plan.", 5.3),
             ("Pick a chapter and how many cards", "Then tap Generate flashcards.", 11.1),
             ("Start your review", "Tap Review and think of the answer before you look.", 20),
             ("Show the answer and rate it", "Again, Hard, Good or Easy: hard cards come back sooner.", 22),
             ("Export your deck", "Save the cards as a PDF or take them to Anki.", 44.3)]),
        ("patient-case-practice", "🧑‍⚕️", "Patient case practice", "Practise on virtual patients", "How to practise on a virtual patient",
         "Take the history, examine, order tests and decide. The case and its feedback come from the chapter you choose.", "0:59",
         ("/medical-case-practice", "More about patient cases"), [
             ("Choose a chapter and meet the patient", "Open a book, tap Patient case practice and pick the level.", 11),
             ("Take the history", "Ask the patient anything, in your own words.", 20.5),
             ("Examine and order tests", "Each finding and result appears in the conversation.", 31.9),
             ("Give your diagnosis and plan", "Type them in and submit.", 41),
             ("Get your score", "See what you did well, what you missed and what the book recommends.", 46)]),
    ]),
    ("Clinical tools", [
        ("drug-interactions", "💊", "Drug interactions", "Check up to 15 drugs at once", "How to check drug interactions",
         "Every pair is checked against FDA prescribing-label text and graded by severity.", "0:51",
         ("/drug-interaction-checker", "More about the interaction checker"), [
             ("Add the drugs", "Open Drugs, type each one (generic or brand) and tap Add.", 15.8),
             ("Tap “Check interactions”", "Read the bottom line first: it sums up what was found.", 22),
             ("Go through the pairs", "The most serious are on top, each with its source.", 28),
             ("Filter the results", "Show one severity, or only food, alcohol or pregnancy warnings.", 41),
             ("Save the result", "Keep it as a PDF for your records.", 47.5)]),
        ("drug-lookup", "🔎", "Drug LookUp", "Everything about one drug", "How to look up a drug",
         "Read a drug's full monograph, search inside it, or ask about a dose in your own words.", "0:56", None, [
             ("Open Drugs and tap Drug LookUp", "Type the drug, generic or brand, and pick it from the list.", 9),
             ("Read its monograph", "Dosing, safety, pharmacokinetics, toxicology and more.", 14),
             ("Find any word in it", "For example CrCl, to go straight to the kidney doses.", 24),
             ("Or tap Ask AI", "Type your question in your own words.", 36.7),
             ("Read the answer", "The dose comes first, then what to watch for.", 42)]),
        ("patient-drug-lists", "🩺", "Patient drug lists" + BETA, "Safer prescribing for each patient", "How to check a patient's drug list",
         "Keep a medication list for each patient and see its alerts. This part is new and still being tested, so check its results.", "0:51",
         ("/renal-dose-adjustment", "More about kidney doses and older adults"), [
             ("Add a patient", "Use initials or a nickname, never a full name.", 11.6),
             ("Add the creatinine", "With age, sex and weight it gives the kidney function that doses are checked against.", 14),
             ("Add the drugs one by one", "Each drug is checked as you add it.", 28),
             ("Read the alerts", "Interactions, kidney doses and other risks, with what to do about each.", 34),
             ("Save the list", "Keep the list and its alerts as a PDF.", 46)]),
        ("calculators", "🧮", "Clinical calculators", "53 calculators with interpretation", "How to use the clinical calculators",
         "Enter the values and get the result, what it means and the reference it comes from.", "0:55",
         ("/clinical-calculators", "See all 53 calculators"), [
             ("Open Calculators", "Browse by topic: kidney, heart, lungs, emergency and more.", 5.1),
             ("Or search by name", "Type a few letters, such as CHA.", 12.5),
             ("Fill in your patient's details", "The score updates as you tap.", 19),
             ("Read what it means", "The result, its interpretation and the source below it.", 23),
             ("Keep your favourites on top", "Tap the star next to a calculator.", 51.4)]),
    ]),
]
ALL = [c for _, cats in CATS for c in cats]
V = 1   # the pictures' version (they are cached for a day)


def plain(name: str) -> str:
    return re.sub(r"<[^>]+>", "", name).strip()


def _shell(title: str, desc: str, path: str, main: str) -> str:
    """The page in guides.html's header and footer."""
    s = open(os.path.join(SITE, "pages", "guides.html"), encoding="utf-8").read()
    e = html.escape
    s = re.sub(r"<title>.*?</title>", lambda m: f"<title>{e(title)} · Medical Toolkit</title>", s, count=1)
    s = re.sub(r'(<meta name="description" content=")[^"]*', lambda m: m.group(1) + e(desc), s, count=1)
    s = re.sub(r'(<meta property="og:title" content=")[^"]*', lambda m: m.group(1) + e(title) + " · Medical Toolkit", s, count=1)
    s = re.sub(r'(<meta property="og:description" content=")[^"]*', lambda m: m.group(1) + e(desc), s, count=1)
    s = s.replace(f"{ORIGIN}/guides", ORIGIN + path)
    s = s.replace('<a href="/guides" aria-current="page">', '<a href="/guides">')
    s = s.replace('<a href="/how-it-works">', '<a href="/how-it-works" aria-current="page">', 1)
    return re.sub(r'<main id="main" class="subpage">.*?(?=<section class="end">)', lambda m: f'<main id="main" class="subpage">\n{main}', s, flags=re.S)


def card(c, small=False) -> str:
    slug, icon, name, line = c[:4]
    more = "" if small else f'<span class="gcard-more">{len(c[8])} steps · video {c[6]} →</span>'
    return (f'      <a class="gcard" href="/how-it-works/{slug}"><span class="gcard-i" aria-hidden="true">{icon}</span>'
            f"<h3>{name}</h3><p>{line}</p>{more}</a>\n")


def hub() -> str:
    groups = "".join(f'    <h2 class="how-g">{g}</h2>\n    <div class="gcards">\n{"".join(card(c) for c in cats)}    </div>\n' for g, cats in CATS)
    return _shell("How it works", "How to use each part of Medical Toolkit, step by step with screenshots and a one-minute video: ask your "
                  "books, summaries, quizzes, flashcards, patient cases, drug interactions and calculators.", "/how-it-works",
                  f'''<section id="how" class="sec sec-alt">
  <div class="wrap">
    <h1>How it works</h1>
    <p class="sec-lede">Pick a part of the app. Each one opens its own page with the steps, screenshots and a one-minute video.</p>
{groups}    <p class="center"><a class="btn btn-line" href="https://t.me/medical_toolkit" rel="noopener">All the videos in our Telegram channel</a></p>
  </div>
</section>
''')


def page(i: int) -> str:
    slug, icon, name, line, title, intro, length, more, steps = ALL[i]
    n = plain(name).replace("Beta", "").strip()
    items = "".join(
        f'''      <li><figure class="phone"><img src="/site/img/how/{slug}-{k}.webp?v={V}" width="560" height="1000" loading="lazy" decoding="async" alt="{html.escape(n)}, step {k}: {html.escape(h)}"></figure>
        <div><span class="n">{k}</span><h3>{h}</h3><p>{t}</p></div></li>
''' for k, (h, t, _) in enumerate(steps, 1))
    link = f'\n        <p><a href="{more[0]}">{more[1]} →</a></p>' if more else ""
    before = ALL[i - 1] if i else None
    after = ALL[i + 1] if i + 1 < len(ALL) else None
    label = lambda c: plain(c[2]).replace("Beta", "").strip()  # noqa: E731
    nav = (f'<a href="/how-it-works/{before[0]}">← {label(before)}</a>' if before else "<span></span>") + \
        '<a href="/how-it-works">All categories</a>' + \
        (f'<a href="/how-it-works/{after[0]}">{label(after)} →</a>' if after else "<span></span>")
    return _shell(title, f"{intro} {len(steps)} steps with screenshots and a short video.", f"/how-it-works/{slug}", f'''<section class="sec sec-alt how-top">
  <div class="wrap">
    <p class="crumb"><a href="/how-it-works">How it works</a> › {n}</p>
    <div class="how-head">
      <div>
        <h1>{title}{BETA if BETA in name else ""}</h1>
        <p class="sec-lede">{intro}</p>
        <p><a class="btn btn-main btn-lg" href="/webapp/">Try it in the app</a></p>{link}
      </div>
      <figure class="phone"><a class="vid" href="/site/videos/{slug}.mp4" aria-label="Watch the video: {n}, {length}"><img src="/site/img/how/{slug}-video.webp?v={V}" width="560" height="995" decoding="async" alt="Video: {title}"><span class="vid-play"><span aria-hidden="true">▶</span> Watch · {length}</span></a></figure>
    </div>
  </div>
</section>
<section class="sec">
  <div class="wrap">
    <h2>Step by step</h2>
    <ol class="how-steps">
{items}    </ol>
    <nav class="how-nav" aria-label="Other categories">{nav}</nav>
  </div>
</section>
''')


def pictures() -> None:
    from concurrent.futures import ThreadPoolExecutor
    out = os.path.join(SITE, "img", "how")
    os.makedirs(out, exist_ok=True)
    jobs = []
    for c in ALL:
        jobs.append((c[0], "video", 0.9, "scale=560:-2"))
        jobs += [(c[0], k, s[2], "crop=882:1574:99:285,scale=560:1000") for k, s in enumerate(c[8], 1)]

    def take(j):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(j[2]), "-i", os.path.join(SITE, "videos", j[0] + ".mp4"), "-frames:v", "1",
                        "-vf", j[3], "-c:v", "libwebp", "-quality", "80", os.path.join(out, f"{j[0]}-{j[1]}.webp")], check=True)
    with ThreadPoolExecutor(4) as ex:
        list(ex.map(take, jobs))


def build() -> None:
    os.makedirs(os.path.join(SITE, "how"), exist_ok=True)
    with open(os.path.join(SITE, "pages", "how-it-works.html"), "w", encoding="utf-8") as f:
        f.write(hub())
    for i, c in enumerate(ALL):
        with open(os.path.join(SITE, "how", c[0] + ".html"), "w", encoding="utf-8") as f:
            f.write(page(i))


if __name__ == "__main__":
    if "--pictures" in sys.argv:
        pictures()
    build()
    print(len(ALL), "categories")
