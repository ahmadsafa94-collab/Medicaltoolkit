"""
The app on a phone (owner, 23 Dec 2026), in a real browser:
  1. a tab opens at its top (Drugs opened scrolled down, its own tabs out of sight); Back out of a book returns to the place;
  2. the reader's highlighter is a floating button, in reach wherever the page is scrolled to, also in full screen;
  3. the plans: Buy a plan leads to this site's checkout; Contact us opens Telegram and WhatsApp;
  4. the shelf holds books only; what to do next is under the "For you" button.
Run: python test_app_fixes.py  (prints "APP FIXES OK"). SHOTS_DIR=<folder> saves pictures.
"""
import io
import json
import os

import test_web_start as tws

SHOTS = os.environ.get("SHOTS_DIR")
BOOK = {"book_id": "b1", "title": "Fish's Clinical Psychopathology", "page_count": 3}
TODAY = {"due": [{"book_id": "b1", "title": BOOK["title"], "count": 25}], "last_book": {"book_id": "b1", "title": BOOK["title"], "page": 11}, "weak": []}
INVIEW = """s => { const r = document.querySelector(s).getBoundingClientRect(), e = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
  return r.width > 0 && r.top >= 0 && r.bottom <= innerHeight && r.left >= 0 && r.right <= innerWidth && !!e && !!e.closest(s); }"""


def _long_pdf() -> bytes:
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(420, 1500))
    for _ in range(3):
        c.setFont("Helvetica", 18)
        for i in range(48):
            c.drawString(24, 1460 - i * 30, f"Line {i} the elevated mood in mania")
        c.showPage()
    c.save()
    return buf.getvalue()


def _check(page, url):
    def shot(name):
        assert page.evaluate("document.documentElement.scrollWidth") <= 390, name
        if SHOTS:
            os.makedirs(SHOTS, exist_ok=True)
            page.screenshot(path=f"{SHOTS}/fix-{name}.png")

    page.goto(url)
    page.wait_for_selector(".app-dialog-msg")
    page.click(".app-dialog button[data-v='1']")

    # 4. an empty shelf: only that, and one thing to do; the suggestions are in their own sheet
    page.click('#tabbar [data-tab="view-shelf"]')
    page.wait_for_selector("#shelf-empty.shelf-blank .btn")
    assert page.locator("#view-shelf .start-card").count() == 0 and not tws._visible(page, "#foryou-count")
    shot("empty-shelf")
    page.click("#btn-foryou")
    text = page.inner_text(".foryou")
    assert "START HERE" in text.upper() and "Check two drugs" in text and "TODAY" not in text.upper(), text
    page.wait_for_timeout(200)
    assert page.evaluate(INVIEW, ".foryou-close")
    shot("foryou-new")
    page.click(".foryou [data-start=calc]")
    tws._wait_for(page, "!document.getElementById('view-calc').hidden")
    assert not tws._visible(page, "#action-sheet-backdrop")

    # with books: the count on the button, Today first
    page.click('#tabbar [data-tab="view-shelf"]')
    page.wait_for_timeout(600)      # the shelf's own load
    page.evaluate("([b, t]) => { shelfBooks = Array.from({length: 40}, (_, i) => ({...b, book_id: 'b' + i})); todayData = t; renderMyShelf(); }", [BOOK, TODAY])
    assert page.inner_text("#foryou-count") == "2" and page.locator("#view-shelf .start-card").count() == 0
    shot("shelf")
    page.click("#btn-foryou")
    text = page.inner_text(".foryou")
    assert "25 flashcards to review" in text and "Continue reading" in text and "TRY NEXT" in text.upper() and "Upload your first" not in text, text
    page.wait_for_timeout(200)
    shot("foryou")
    page.click(".foryou-close")

    # 1. a scrolled shelf, then Drugs: at its top, with its tabs in sight; a tab inside it as well
    page.evaluate("document.getElementById('view-drugs').style.minHeight = '2000px'")
    page.evaluate("window.scrollTo(0, 500)")
    assert page.evaluate("scrollY") > 300
    page.click('#tabbar [data-tab="view-drugs"]')
    assert page.evaluate("scrollY") == 0 and page.evaluate(INVIEW, '#view-drugs .subtab[data-drugtab="lookup"]')
    shot("drugs")
    page.evaluate("window.scrollTo(0, 400)")
    page.evaluate("drugsTab('lookup')")
    assert page.evaluate("scrollY") == 0
    # into a book from a scrolled shelf: its top; Back: where the shelf was
    page.evaluate("showView('view-shelf'); window.scrollTo(0, 420); showView('view-book')")
    assert page.evaluate("scrollY") == 0
    page.evaluate("viewStack.pop(); showView('view-shelf', { pushHistory: false })")
    assert page.evaluate("scrollY") == 420, page.evaluate("scrollY")

    # 2. the highlighter
    page.evaluate("""async (b) => { currentBook = b; showView('view-reader'); readerState.pdf = await openPdfWithRetry('/api/t/pdf', 1);
      readerState.pageNum = 1; await renderReaderPage(); }""", BOOK)
    tws._wait_for(page, "document.querySelectorAll('#reader-text-layer span').length > 20")
    for full in (False, True):
        if full:
            page.click("#reader-hl-fab")       # off again
            assert page.get_attribute("#reader-hl-fab", "aria-pressed") == "false" and not tws._visible(page, "#reader-hl-palette")
            page.evaluate("setReaderFullscreen(true)")
            page.wait_for_timeout(500)
        page.evaluate("readerScrollBy(500, false)")
        page.wait_for_timeout(150)
        assert full or page.evaluate("scrollY + document.getElementById('reader-canvas-wrap').scrollTop") > 200   # full screen fits the page
        assert page.evaluate(INVIEW, "#reader-hl-fab"), full
        shot(f"reader-{'full' if full else 'page'}-off")
        page.click("#reader-hl-fab")
        assert page.evaluate("readerHlMode") is True
        for sel in ('[data-hl-pick="yellow"]', '[data-hl-pick="pink"]', '[data-hl-scroll="1"]', "#reader-hl-fab"):
            assert page.evaluate(INVIEW, sel), (full, sel)
        color = "green" if full else "pink"
        page.click(f'[data-hl-pick="{color}"]')
        assert page.evaluate("hlColor") == color
        assert page.evaluate("getComputedStyle(document.getElementById('reader-hl-fab')).backgroundColor") == ("rgb(47, 181, 101)" if full else "rgb(240, 85, 154)")
        page.wait_for_timeout(2700)
        shot(f"reader-{'full' if full else 'page'}-on")
    page.evaluate("setHlMode(false); setReaderFullscreen(false); showView('view-shelf')")

    # 3. plans and contact
    page.evaluate("showPlansSheet('', '')")
    box = "#plans-sheet [data-buy-buttons]"
    assert page.inner_text(f"{box} [data-checkout] b") == "Buy a plan" and not tws._visible(page, f"{box} [data-contact-ways]")
    page.click(f"{box} [data-contact]")
    tws._wait_for(page, f"document.querySelectorAll('{box} [data-contact-ways] a').length === 2")
    links = page.eval_on_selector_all(f"{box} [data-contact-ways] a", "a => a.map(x => x.href)")
    assert links == ["https://t.me/uptodate_admin", "https://wa.me/447400000000"], links
    page.locator(f"{box} [data-contact]").scroll_into_view_if_needed()
    shot("contact")
    page.click(f"{box} [data-checkout]")
    page.wait_for_url("**/checkout")


def main():
    from playwright.sync_api import sync_playwright
    server, url = tws._serve()
    pdf, errors = _long_pdf(), []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=tws._chromium())
            page = browser.new_context(viewport={"width": 390, "height": 760}, has_touch=True).new_page()
            page.set_default_timeout(10000)
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.route("**/api/t/pdf", lambda r: r.fulfill(status=200, content_type="application/pdf", body=pdf))
            page.route("**/api/checkout/options", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps(
                {"items": [], "methods": {"international": [], "local": []}, "contact": {"telegram": "uptodate_admin", "whatsapp": "447400000000"}, "me": None})))
            _check(page, url)
            browser.close()
    finally:
        server.should_exit = True
        tws.shutil.rmtree(tws._tmp, ignore_errors=True)
    assert not errors, errors


if __name__ == "__main__":
    main()
    print("APP FIXES OK")
