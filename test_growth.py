"""
The calculator pages, the Today section and the credits wording (owner, 22 Dec 2026).
  1. every calculator page is served, in the sitemap and robots, linked from /clinical-calculators, committed as generated;
     its points add up and its cut-offs are the ones the app's calculator gives (thousands of random patients);
  2. /api/today: cards due, the last opened book, weak chapters (latest quiz only), nothing of a locked specialty book;
  3. in the browser: a page's button opens that calculator; the Today cards show and open the right tool;
  4. "about N questions" on the Plans page and in the FAQ follows config.TIERS.
Run: python test_growth.py  (prints "GROWTH OK"). GROWTH_SHOTS=dir saves screenshots.
"""
import os
import random
import re
import shutil
import time
import urllib.request

import test_web_start as ws  # its server and browser helpers (and the test environment)

import accounts
import build_topics
import calculators
import config
import flashcards
import library
import promos
import subscriptions
import webapp_api

SHOTS = os.environ.get("GROWTH_SHOTS")
HERE = os.path.dirname(os.path.abspath(__file__))


def _get(url):
    with urllib.request.urlopen(url) as r:
        return r.status, r.read().decode()


def _in(rng, score):
    """Is this score in a page's range text ("0 to 1", "2", "4 or less", "More than 4", "2 or more")?"""
    n = [float(x) for x in re.findall(r"-?\d+", rng.replace("−", "-"))]
    if " to " in rng:
        return n[0] <= score <= n[1]
    if "or less" in rng:
        return score <= n[0]
    if "More than" in rng:
        return score > n[0]
    return score >= n[0] if "or more" in rng else score == n[0]


def check_cutoffs():
    rnd = random.Random(7)
    for p in build_topics.CALC_PAGES:
        inputs, seen = calculators.CALCS[p["id"]]["inputs"], set()
        bands = build_topics._calc_bands(p)
        for k in range(1500):
            share = rnd.random()     # few to many items, so every band is reached
            raw = {}
            for i in inputs:
                if i["type"] == "check":
                    raw[i["key"]] = rnd.random() < share
                elif i["type"] == "choice":
                    n = len(i["options"])
                    raw[i["key"]] = min(n - 1, int(rnd.random() * n * (0.3 + share))) if rnd.random() < .7 else rnd.randrange(n)
                    if i["key"] == "sex":
                        raw["sex"] = rnd.randrange(2)
                else:
                    raw[i["key"]] = {"age": rnd.randint(18, 95), "bili": round(rnd.uniform(.3, 6), 1),
                                     "alb": round(rnd.uniform(1.5, 5), 1), "inr": round(rnd.uniform(.8, 4), 1)}[i["key"]]
            out = calculators.compute(p["id"], raw)
            score = float(out["results"][0][1])
            if p["id"] == "cha2ds2vasc":
                female = 1 if raw["sex"] == 1 else 0
                hit = bands[min(2, max(0, int(score) - female))]
                want = 0 if raw["age"] < 65 else 1 if raw["age"] < 75 else 2        # the page's points
                want += female + sum(i["points"] for i in inputs if i["type"] == "check" and raw[i["key"]])
                assert want == score, (raw, score)
            else:
                hits = [b for b in bands if _in(b[0], score)]
                assert len(hits) == 1, (p["slug"], score, hits)
                hit = hits[0]
            seen.add(hit[0])
            says = out["interpretation"]
            key = hit[1].split(":")[0]
            assert says.lower().startswith(key.lower()), (p["slug"], score, says, hit)
        assert seen == {b[0] for b in bands}, (p["slug"], seen)        # every band was checked


def check_pages(base):
    robots, sitemap = _get(base + "/robots.txt")[1], _get(base + "/sitemap.xml")[1]
    hub = _get(base + "/clinical-calculators")[1]
    slugs = [p["slug"] for p in build_topics.CALC_PAGES]
    assert tuple(slugs) == webapp_api._CALC_SLUGS and len(slugs) == 12
    folder = {n: open(os.path.join(build_topics.OUT, n), encoding="utf-8").read() for n in os.listdir(build_topics.OUT)}
    build_topics.build()
    assert folder == {n: open(os.path.join(build_topics.OUT, n), encoding="utf-8").read() for n in os.listdir(build_topics.OUT)}
    for p in build_topics.CALC_PAGES:
        status, page = _get(f"{base}/{p['slug']}")
        assert status == 200 and f'href="/webapp/?calc={p["id"]}"' in page and "{" not in re.sub(r"<script.*?</script>", "", page, flags=re.S), p["slug"]
        assert f'href="/{p["slug"]}"' in hub and f"/{p['slug']}</loc>" in sitemap and f"Allow: /{p['slug']}\n" in robots
        assert calculators.CALCS[p["id"]]["ref"].split(".")[0] in page.replace("&amp;", "&")
    plans, faq = _get(base + "/plans")[1], _get(base + "/faq")[1]
    for t in config.TIERS.values():
        n = t["monthly_credits"]
        assert f"{n} AI credits a month: about {n // 2} questions" in plans and f"about {n // 2}" in faq
    assert '<span class="beta">Beta</span>' in _get(base + "/how-it-works")[1] and '<span class="beta">Beta</span>' in _get(base + "/")[1]


def _book(uid, title):
    folder = os.path.join(ws._tmp, str(uid), "library")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, title + ".pdf")
    with open(path, "wb") as f:
        f.write(ws._pdf_bytes())
    return library.add_book(uid, title, path, 1)


def _quiz(uid, bid, chapters, pct, ago_days, total=10):
    library.save_quiz_attempt(uid, bid, {"attempt_id": f"a{pct}{ago_days}", "created_at": time.time() - ago_days * 86400,
                                         "difficulty": "easy", "chapter_titles": chapters, "questions": [], "answers": [],
                                         "correct_count": 0, "total": total, "percentage": pct})


def _study(uid):
    a, b = _book(uid, "Internal Medicine"), _book(uid, "Pediatrics")
    flashcards.add_cards(uid, a, "Internal Medicine", "Heart", [0], [{"front": "Q", "back": "A"}] * 3)
    _quiz(uid, a, ["Heart failure"], 40, 1)
    _quiz(uid, a, ["Arrhythmia"], 30, 5)
    _quiz(uid, a, ["Arrhythmia"], 90, 1)            # done better since: not weak any more
    _quiz(uid, a, ["Old one"], 10, 60)              # too long ago
    _quiz(uid, a, ["Two questions"], 0, 1, total=2)  # too few to say
    library.touch_opened(uid, b)
    library.set_bookmark(uid, b, 1)
    return a, b


def check_today():
    uid = 7101
    assert library.today(uid) == {"due": [], "due_total": 0, "last_book": None, "weak": []}
    a, b = _study(uid)
    t = library.today(uid)
    assert t["due"] == [{"book_id": a, "title": "Internal Medicine", "count": 3}] and t["due_total"] == 3
    assert t["last_book"] == {"book_id": b, "title": "Pediatrics", "page": 1}
    assert [(w["chapter"], w["percentage"]) for w in t["weak"]] == [("Heart failure", 40)], t
    # a specialty book's cards don't show once there is no plan for it
    sh = "shtoday01"
    library.upsert_shared_ref(uid, sh, {"title": "Library", "pdf_path": "/x.pdf", "page_count": 2})
    flashcards.add_cards(uid, sh, "Library", "One", [0], [{"front": "Q", "back": "A"}])
    assert library.today(uid)["due_total"] == 3
    subscriptions.grant_premium(uid, 30, source="admin", tier="basic")
    assert library.today(uid)["due_total"] == 4


def _shot(page, name, full=False):
    if SHOTS:
        page.wait_for_timeout(300)
        page.screenshot(path=os.path.join(SHOTS, name + ".png"), full_page=full)


def check_browser(base, url):
    from playwright.sync_api import sync_playwright
    accounts.create_account("study.one", "Pw-12345", "", "", 30, "pro")
    token = accounts.web_login("study.one", "Pw-12345", "1.1.1.1")[0]
    _study(accounts.web_session(token)["uid"])
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=ws._chromium())
        ctx, page, errors = ws._new_page(browser)
        for w, tag in ((390, "phone"), (1280, "desk")):
            page.set_viewport_size({"width": w, "height": 844})
            for p in build_topics.CALC_PAGES:
                page.goto(f"{base}/{p['slug']}")
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"), (p["slug"], w)
                if p["id"] in ("curb65", "child_pugh", "phq9"):
                    _shot(page, f"{tag}-{p['id']}", full=True)
        page.goto(base + "/curb-65-calculator")
        page.click("a[href='/webapp/?calc=curb65']")
        ws._wait_for(page, "!document.getElementById('view-calc').hidden && !!document.querySelector('.calc-title') && document.querySelector('.calc-title').textContent === 'CURB-65'")
        assert not errors, errors
        ctx.close()
        # Today
        ctx, page, errors = ws._new_page(browser)
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(url + "?login=1")
        ws._wait_for(page, "document.activeElement && document.activeElement.id === 'login-user'")
        page.fill("#login-user", "study.one")
        page.fill("#login-pass", "Pw-12345")
        page.click("#login-go")
        # (the address still says login=1, which only matters without a session)
        ws._wait_for(page, "document.getElementById('foryou-count').textContent === '3'")
        ws._wait_for(page, "!document.getElementById('splash')")
        page.click("#tabbar [data-tab='view-shelf']")
        assert page.locator("#view-shelf .start-card").count() == 0     # the shelf: books only
        page.click("#btn-foryou")
        assert page.locator(".foryou [data-today]").count() == 3
        _shot(page, "today")
        text = page.inner_text(".foryou")
        assert "3 flashcards to review" in text and "Continue reading" in text and "40% on your last quiz" in text and "Heart failure" in text, text
        page.click(".foryou [data-today='flashcards']")
        page.wait_for_selector(".flash-mode-btn[data-mode='due']")
        assert "Internal Medicine" in page.inner_text("#book-title")
        page.click("#tabbar [data-tab='view-shelf']") if ws._visible(page, "#tabbar") else page.evaluate("goBack(); goBack()")
        ws._wait_for(page, "!document.getElementById('view-shelf').hidden && !document.getElementById('foryou-count').hidden")
        page.click("#btn-foryou")
        page.click(".foryou [data-today='read']")
        ws._wait_for(page, "!document.getElementById('view-reader').hidden")
        assert not errors, errors
        browser.close()


def test_growth():
    promos.WEB_TRIALS_PER_DAY = 5
    ws.web_guest.IDS_PER_IP_PER_DAY = 10
    server, url = ws._serve()
    base = url.replace("/webapp/", "")
    try:
        check_cutoffs()
        check_pages(base)
        check_today()
        check_browser(base, url)
    finally:
        server.should_exit = True
        shutil.rmtree(ws._tmp, ignore_errors=True)


if __name__ == "__main__":
    test_growth()
    print("GROWTH OK")
