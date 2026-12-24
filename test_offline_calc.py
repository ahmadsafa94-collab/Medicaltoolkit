"""
The calculators without internet (owner, 22 Dec 2026).
  1. calc-engine.js, offline.html and sw.js are what build_offline.py makes from the Python formulas;
  2. the browser's version answers exactly as the server's: every calculator, 53 x 400 inputs (typical, extreme, exact
     cut-offs, other units, typed text, missing and impossible values), the same results, meaning, notes and errors;
  3. in the browser: the website opens with no connection to the calculators and works one out; an app already open keeps
     calculating when the connection drops; back online the app itself opens again.
Run: python test_offline_calc.py  (prints "OFFLINE CALC OK"). OFFLINE_SHOTS=dir saves screenshots.
"""
import datetime
import json
import os
import random
import shutil
import subprocess
import tempfile

import build_offline
import calculators

HERE = os.path.dirname(os.path.abspath(__file__))
SHOTS = os.environ.get("OFFLINE_SHOTS")


def check_generated():
    names = ("calc-engine.js", "offline.html", "sw.js")
    read = lambda: {n: open(os.path.join(HERE, "webapp", n), encoding="utf-8").read() for n in names}  # noqa: E731
    before = read()
    build_offline.build()
    assert read() == before, "run python3 build_offline.py and commit"


def _numbers_in(calc_id):
    """Every number written in this calculator's formula: its cut-offs are among them."""
    import inspect
    import re
    src = inspect.getsource(calculators.CALCS[calc_id]["fn"])
    return [float(x) for x in re.findall(r"(?<![\w.])\d+(?:\.\d+)?", src)]


def _number(rnd, i, cuts):
    lo, hi = i["min"], i["max"]
    pick = rnd.random()
    unit = rnd.randrange(len(i["units"])) if i.get("units") and rnd.random() < .4 else 0
    if pick < .25:
        near = [c for c in cuts if lo <= c <= hi] or [lo, hi]
        x = rnd.choice(near) + rnd.choice([0, 0, 0, .1, -.1, 1, -1, .5])
    elif pick < .32:
        x = rnd.choice([lo, hi, lo * .5, hi * 1.5, 0, -1])
    elif pick < .62:
        x = lo + (hi - lo) * rnd.random() ** 3
    else:
        x = rnd.uniform(lo, hi)
    x = round(x, rnd.choice([0, 1, 1, 2, 3]))
    if unit:
        x = round(x / i["units"][unit][1], rnd.choice([0, 1, 2]))
    if rnd.random() < .3:
        x = rnd.choice([str(x), str(x).replace(".", ","), f" {x} ", f"{int(x)}"])
    elif float(x).is_integer() and rnd.random() < .7:
        x = int(x)
    if rnd.random() < .015:
        x = rnd.choice(["", " ", "abc", "1.2.3", None, True, "1e1", ".5", "5.", "nan", "inf", "0x10", "-"])
    return x, unit


def _cases():
    rnd = random.Random(2212)
    today = datetime.date.today()
    out = []
    for cid, c in calculators.CALCS.items():
        cuts = _numbers_in(cid)
        for _ in range(400):
            raw, share = {}, rnd.random()
            for i in c["inputs"]:
                k = i["key"]
                if i["type"] == "num":
                    if i.get("optional") and rnd.random() < .4:
                        continue
                    raw[k], unit = _number(rnd, i, cuts)
                    if i.get("units"):
                        raw[k + "__unit"] = unit if rnd.random() < .995 else 9
                elif i["type"] == "check":
                    raw[k] = rnd.random() < share
                elif i["type"] == "choice":
                    if rnd.random() < .01:
                        raw[k] = rnd.choice([None, "", 99, -1, True, "1"])
                    else:
                        raw[k] = rnd.randrange(len(i["options"]))
                else:
                    raw[k] = (today - datetime.timedelta(days=rnd.randint(-5, 330))).isoformat() if rnd.random() < .97 \
                        else rnd.choice(["", "2026-02-30", "x"])
            out.append((cid, raw))
    return out


NODE = """
const m = require(process.argv[2]);
const cases = JSON.parse(require("fs").readFileSync(process.argv[3], "utf8"));
const out = cases.map(([id, raw]) => { try { return m.compute(id, raw); } catch (e) { return { error: e.message }; } });
process.stdout.write(JSON.stringify({ catalog: m.catalog(), out }));
"""


def check_same():
    cases = _cases()
    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, "run.js"), "w") as f:
            f.write(NODE)
        with open(os.path.join(tmp, "cases.json"), "w") as f:
            json.dump(cases, f)
        r = subprocess.run(["node", os.path.join(tmp, "run.js"), os.path.join(HERE, "webapp", "calc-engine.js"),
                            os.path.join(tmp, "cases.json")], capture_output=True, text=True, timeout=90,
                           env={**os.environ, "TZ": "UTC"})
    assert r.returncode == 0, r.stderr[-1500:]
    js = json.loads(r.stdout)
    assert js["catalog"] == json.loads(json.dumps({"categories": calculators.CATEGORIES, "calculators": calculators.catalog()}))
    wrong, good, texts = [], {}, {}
    for (cid, raw), got in zip(cases, js["out"]):
        try:
            want = json.loads(json.dumps(calculators.compute(cid, raw)))
            good[cid] = good.get(cid, 0) + 1
            texts.setdefault(cid, set()).add(want["interpretation"])
        except calculators.CalcError as e:
            want = {"error": str(e)}
        if want != got:
            wrong.append((cid, raw, want, got))
    assert not wrong, f"{len(wrong)} of {len(cases)} differ, e.g. " + "\n".join(map(str, wrong[:6]))
    low = {c: good.get(c, 0) for c in calculators.CALCS if good.get(c, 0) < 60}
    assert not low, f"too few valid cases to compare: {low}"
    print(f"   {len(cases)} inputs, {sum(good.values())} results, {sum(map(len, texts.values()))} different meanings: all equal")


def check_browser():
    import test_web_start as ws
    from playwright.sync_api import sync_playwright
    import promos
    promos.WEB_TRIALS_PER_DAY = 5
    server, url = ws._serve()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=ws._chromium())
            ctx, page, errors = ws._new_page(browser)
            page.set_viewport_size({"width": 390, "height": 844})
            page.goto(url)
            ws._wait_for(page, "!!(navigator.serviceWorker && navigator.serviceWorker.controller)")
            page.wait_for_selector(".app-dialog-msg")
            page.click(".trial-welcome button[data-v='1']")
            # the connection drops with a calculator open
            page.evaluate("showView('view-calc'); openCalculators()")
            page.wait_for_selector(".calc-row")
            page.evaluate("openCalc('curb65')")
            ctx.set_offline(True)
            page.check("#calc-inputs [data-key='u']")
            page.check("#calc-inputs [data-key='age']")
            ws._wait_for(page, "document.getElementById('calc-result').innerText.includes('Moderate severity')")
            # the app opened with no connection
            for target in (url, url + "?calc=egfr"):
                page.goto(target)
                page.wait_for_selector(".calc-row", state="attached")
                assert "You're offline" in page.inner_text("body")
                assert page.evaluate("document.querySelectorAll('.calc-row').length") >= 53
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
                if SHOTS:
                    page.screenshot(path=os.path.join(SHOTS, f"offline-{'form' if 'calc=' in target else 'list'}.png"))
            assert page.is_visible("#calc-form-view"), (page.url, errors, page.inner_text("body")[:300])
            page.fill("#calc-inputs [data-key='age']", "60")
            page.fill("#calc-inputs [data-key='cr']", "1.2")
            page.click(".calc-opt[data-opt='0']")
            want = calculators.compute("egfr", {"age": 60, "sex": 0, "cr": 1.2})
            ws._wait_for(page, f"document.querySelector('.calc-res-value strong') && document.querySelector('.calc-res-value strong').textContent === '{want['results'][0][1]}'")
            ctx.set_offline(False)
            page.goto(url)
            ws._wait_for(page, "!!document.getElementById('view-shelf')")
            bad = [e for e in errors if "ERR_INTERNET" not in str(e) and "Failed to fetch" not in str(e) and "Failed to load" not in str(e)]
            assert not bad, bad
            browser.close()
    finally:
        server.should_exit = True
        shutil.rmtree(ws._tmp, ignore_errors=True)


if __name__ == "__main__":
    check_generated()
    check_same()
    check_browser()
    print("OFFLINE CALC OK")
