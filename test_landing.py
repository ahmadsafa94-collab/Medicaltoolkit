"""
medicaltoolkit.app's landing page (owner, 21 Dec 2026: a landing page for everyone, information only, the app behind
Try the app):
  1. / is the landing page (not a redirect), with the site's CSP, a title, description, share image and the new logo;
     robots.txt and sitemap.xml answer; every picture and style it uses is served;
  2. in a browser: no page errors, nothing from other sites, Try the app goes to /webapp/ (the guest start and its
     trial), Log in (/webapp/?login=1) opens the login screen, even during a guest visit;
  3. opened by Telegram (launch data in the address) it goes straight on to the app, launch data kept;
  4. a phone-width page doesn't scroll sideways.
Run: python test_landing.py (prints "LANDING OK"). Set LANDING_SHOTS to a folder to keep screenshots.
"""
import os
import re
import urllib.request

import test_web_start as tws  # noqa: E402  (its environment and server)


def _get(url):
    with urllib.request.urlopen(url) as r:
        return r.status, r.headers, r.read()


def test_landing():
    from playwright.sync_api import sync_playwright
    tws.promos.WEB_TRIALS_PER_DAY = 5
    server, app_url = tws._serve()
    base = app_url[: -len("/webapp/")]
    shots = os.environ.get("LANDING_SHOTS")
    try:
        # 1. the page and its files
        st, h, body = _get(base + "/")
        html = body.decode()
        assert st == 200 and h["Content-Type"].startswith("text/html"), (st, h)
        assert "script-src 'self'" in h.get("Content-Security-Policy", ""), h
        assert "<title>Medical Toolkit" in html and 'name="description"' in html and 'og:image' in html
        assert "Try the app" in html and 'href="/webapp/"' in html and 'href="/webapp/?login=1"' in html
        assert "logo-medical-toolkit" not in html and "Medic Toolkit" not in html        # the new logo, the new name
        for path in sorted(set(re.findall(r'(?:src|href)="(/(?:site|webapp)/[^"#?]+)', html))):
            assert _get(base + path)[0] == 200, path
        st, h, body = _get(base + "/robots.txt")
        assert st == 200 and b"Sitemap: https://medicaltoolkit.app/sitemap.xml" in body and b"Disallow: /api/" in body
        st, h, body = _get(base + "/sitemap.xml")
        assert st == 200 and b"<loc>https://medicaltoolkit.app/</loc>" in body
        assert _get(base + "/site/img/og.png")[0] == 200
        # Privacy and Terms (21 Dec 2026): served, in the sitemap, linked from the landing page
        for path, title in (("/privacy", "Privacy Policy"), ("/terms", "Terms of Use")):
            st, h, body = _get(base + path)
            assert st == 200 and f"<h1>{title}</h1>".encode() in body and "script-src 'self'" in h["Content-Security-Policy"], path
            assert f'href="{path}"' in html, path
            assert f"<loc>https://medicaltoolkit.app{path}</loc>".encode() in _get(base + "/sitemap.xml")[2], path
        # Topic pages (21 Dec 2026): served with the CSP, own title/description/canonical, in the sitemap and robots,
        # linked from the landing page, each linking the others; their assets are served
        import build_topics
        robots = _get(base + "/robots.txt")[2]
        sitemap = _get(base + "/sitemap.xml")[2]
        for t in build_topics.TOPICS:
            path = "/" + t["slug"]
            st, h, body = _get(base + path)
            page_html = body.decode()
            assert st == 200 and "script-src 'self'" in h["Content-Security-Policy"], path
            assert f'<link rel="canonical" href="https://medicaltoolkit.app{path}">' in page_html, path
            assert "<h1>" in page_html and 'name="description"' in page_html and 'href="/webapp/"' in page_html, path
            assert f'class="gcard" href="{path}"' in _get(base + "/guides")[2].decode(), path   # a card on the Guides tab
            assert f"<loc>https://medicaltoolkit.app{path}</loc>".encode() in sitemap and f"Allow: {path}\n".encode() in robots, path
            assert all(f'href="/{o["slug"]}"' in page_html for o in build_topics.TOPICS if o is not t), path
            for asset in sorted(set(re.findall(r'(?:src|href)="(/(?:site|webapp)/[^"#?]+)', page_html))):
                assert _get(base + asset)[0] == 200, (path, asset)
        # the committed pages are what build_topics.py makes
        before = {t["slug"]: open(os.path.join(build_topics.OUT, t["slug"] + ".html"), encoding="utf-8").read() for t in build_topics.TOPICS}
        build_topics.build()
        assert all(open(os.path.join(build_topics.OUT, k + ".html"), encoding="utf-8").read() == v for k, v in before.items())
        # Get the app: Android, iPhone/iPad and Telegram guides
        install = _get(base + "/how-to-download")[2].decode()
        assert 'id="install"' in install and "Add to Home screen" in install and "Add to Home Screen" in install and "@Medicaltoolkit_bot" in install
        # The tabs (21 Dec 2026: details moved off the home page): each is its own page, in the menu of every page,
        # in the sitemap; old links to the home page's sections are sent on to them
        tabs = {"/how-it-works": "How it works", "/how-to-download": "How to download the app", "/plans": "Plans",
                "/guides": "Guides", "/faq": "Frequently asked questions"}
        for path, h1 in tabs.items():
            st, h, body = _get(base + path)
            assert st == 200 and f"<h1>{h1}</h1>".encode() in body and "script-src 'self'" in h["Content-Security-Policy"], path
            assert f'<link rel="canonical" href="https://medicaltoolkit.app{path}">'.encode() in body, path
            assert f"<loc>https://medicaltoolkit.app{path}</loc>".encode() in sitemap, path
            for other in ["/", "/privacy", "/terms", "/drug-interaction-checker"] + list(tabs):
                assert f'href="{path}"'.encode() in _get(base + other)[2], (other, path)
            for asset in sorted(set(re.findall(r'(?:src|href)="(/(?:site|webapp)/[^"#?]+)', body.decode()))):
                assert _get(base + asset)[0] == 200, (path, asset)
        for old, new in (("/get-the-app", "/how-to-download"), ("/questions", "/faq"), ("/features", "/how-it-works")):    # renamed 22 Dec 2026
            with urllib.request.urlopen(base + old) as r:
                assert r.url == base + new and r.status == 200, (old, r.url)
        # How it works (28 Dec 2026): the categories on the home page and on the tab, each with its own page
        import build_howto
        import webapp_api
        hub_html = _get(base + "/how-it-works")[2].decode()
        assert ["how-it-works/" + c[0] for c in build_howto.ALL] == list(webapp_api._HOW_SLUGS)
        for c in build_howto.ALL:
            path = "/how-it-works/" + c[0]
            st, h, body = _get(base + path)
            body = body.decode()
            assert st == 200 and f"<h1>{c[4]}" in body and "script-src 'self'" in h["Content-Security-Policy"], path
            assert f'<link rel="canonical" href="https://medicaltoolkit.app{path}">' in body and 'href="/webapp/"' in body, path
            assert f'class="gcard" href="{path}"' in hub_html and f'class="gcard" href="{path}"' in html, path
            assert f"<loc>https://medicaltoolkit.app{path}</loc>".encode() in sitemap and f"Allow: {path}\n".encode() in robots, path
            assert f'href="/site/videos/{c[0]}.mp4"' in body and body.count('<span class="n">') == len(c[8]) >= 4, path
            for asset in sorted(set(re.findall(r'(?:src|href)="(/(?:site|webapp)/[^"#?]+)', body))):
                assert _get(base + asset)[0] == 200, (path, asset)
        # the committed pages are what build_howto.py makes
        files = [os.path.join(build_howto.SITE, "pages", "how-it-works.html")] + [os.path.join(build_howto.SITE, "how", c[0] + ".html") for c in build_howto.ALL]
        made = [open(f, encoding="utf-8").read() for f in files]
        build_howto.build()
        assert [open(f, encoding="utf-8").read() for f in files] == made
        assert len(html) < 16000, len(html)                                    # the home page stays short

        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=tws._chromium())
            try:
                # 2. a visitor: the page, then Try the app
                ctx, page, errors = tws._new_page(browser)
                outside = []
                page.on("request", lambda q: outside.append(q.url) if not q.url.startswith(base) else None)
                for w, name in ((1280, "desktop"), (390, "phone")):
                    page.set_viewport_size({"width": w, "height": 860})
                    page.goto(base + "/")
                    page.wait_for_load_state("networkidle")
                    assert page.evaluate("document.documentElement.scrollWidth") <= w, name
                    if shots:
                        os.makedirs(shots, exist_ok=True)
                        page.screenshot(path=f"{shots}/landing-{name}.png", full_page=True)
                for slug in ("drug-interaction-checker", "clinical-calculators"):
                    for w, name in ((1280, "desktop"), (390, "phone")):
                        page.set_viewport_size({"width": w, "height": 860})
                        page.goto(base + "/" + slug)
                        page.wait_for_load_state("networkidle")
                        assert page.evaluate("document.documentElement.scrollWidth") <= w, (slug, name)
                        if shots:
                            page.screenshot(path=f"{shots}/{slug}-{name}.png", full_page=True)
                # phone: the Menu button opens the tabs as a list, a tab opens its page; old section links move on
                page.set_viewport_size({"width": 390, "height": 860})
                page.goto(base + "/")
                assert not page.is_visible(".nav a[href='/plans']")
                # the menu opens over the page: nothing moves, a tap elsewhere closes it, and it fades rather than jumps
                where = "['.brand', '.menu-btn', 'h1'].map((s) => Math.round(document.querySelector(s).getBoundingClientRect().top))"
                before = page.evaluate(where)
                page.click(".menu-btn")
                page.wait_for_timeout(400)
                assert page.is_visible(".nav a[href='/plans']") and page.evaluate(where) == before, (before, page.evaluate(where))
                assert page.get_attribute(".menu-btn", "aria-expanded") == "true"
                assert page.evaluate("document.documentElement.scrollWidth") <= 390
                if shots:
                    page.screenshot(path=f"{shots}/menu-phone.png")
                page.mouse.click(30, 780)
                page.wait_for_timeout(400)
                assert not page.is_visible(".nav a[href='/plans']") and page.url.startswith(base)
                page.click(".menu-btn")
                page.click(".nav a[href='/plans']")
                page.wait_for_url(base + "/plans")
                page.goto(base + "/#faq")
                page.wait_for_url(base + "/faq")
                page.goto(base + "/features#ask")                               # the old Features page's sections
                page.wait_for_url(base + "/how-it-works/ask-your-books")
                for path in ("/how-it-works", "/how-it-works/ask-your-books", "/how-to-download", "/plans", "/guides", "/faq"):
                    page.goto(base + path)
                    page.wait_for_load_state("networkidle")
                    assert page.evaluate("document.documentElement.scrollWidth") <= 390, path
                    if shots:
                        page.screenshot(path=f"{shots}/tab{path.replace('/', '-')}-phone.png", full_page=True)
                page.set_viewport_size({"width": 1280, "height": 860})
                page.goto(base + "/")
                page.wait_for_load_state("networkidle")
                assert page.is_visible(".nav a[href='/plans']") and not page.is_visible(".menu-btn")
                assert not errors and not outside, (errors, outside)
                assert page.url == base + "/"
                page.set_viewport_size({"width": 1280, "height": 860})
                # the question box is in the app only, not on the home page (owner, 27 Dec 2026)
                assert not page.locator(".hero input, .hero textarea, .hero form").count()
                assert page.get_attribute(".hero .btn-line", "href") == "#how"
                page.click(".hero .btn-main")
                page.wait_for_url(re.compile(r"/webapp/$"))
                page.wait_for_selector(".app-dialog-msg", timeout=15000)       # the guest start's trial welcome
                assert "free" in page.inner_text(".app-dialog-msg").lower()
                page.click(".app-dialog button[data-v='1']")
                page.wait_for_selector("#ask-question", timeout=15000)
                # Log in during that guest visit: the login screen
                page.goto(base + "/webapp/?login=1")
                page.wait_for_selector("#login-sheet:not([hidden]) #login-user", timeout=15000)
                assert tws._visible(page, "#login-user")
                ctx.close()

                # Log in on a phone: the keyboard stays closed (nothing takes the cursor), during the logo and after it
                phone = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
                pp = phone.new_page()
                pp.goto(base + "/")
                pp.tap(".top a[href='/webapp/?login=1']")
                pp.wait_for_selector("#login-sheet:not([hidden])", state="attached", timeout=15000)
                active = "document.activeElement && document.activeElement.tagName"
                pp.wait_for_timeout(300)
                assert pp.locator("#splash").count() and pp.evaluate(active) == "BODY", pp.evaluate(active)
                pp.wait_for_selector("#splash", state="detached", timeout=15000)
                assert tws._visible(pp, "#login-user") and pp.evaluate(active) == "BODY", pp.evaluate(active)
                if shots:
                    pp.screenshot(path=f"{shots}/login-phone.png")
                pp.tap("#login-user")
                assert pp.evaluate("document.activeElement.id") == "login-user"
                phone.close()

                # a new visitor pressing Log in: the login screen, no guest start
                ctx, page, errors = tws._new_page(browser)
                page.goto(base + "/")
                page.click(".top-cta .btn-ghost")
                page.wait_for_selector("#login-sheet:not([hidden]) #login-user", timeout=15000)
                # Buy a subscription on the login screen: the checkout page
                assert tws._visible(page, "#login-buy")
                assert page.get_attribute("#login-buy", "href") == "/checkout"
                assert page.evaluate("localStorage.getItem('mtk_web_guest')") in (None, "", "0"), "a guest was started"
                ctx.close()

                # 3. Telegram opening the root address: on to the app, launch data kept
                ctx, page, errors = tws._new_page(browser)
                page.goto(base + "/#tgWebAppData=x&tgWebAppPlatform=tdesktop&tgWebAppVersion=7.0")
                page.wait_for_url(re.compile(r"/webapp/#tgWebAppData=x"), timeout=10000)
                ctx.close()
            finally:
                browser.close()
    finally:
        server.should_exit = True


if __name__ == "__main__":
    test_landing()
    print("LANDING OK")
