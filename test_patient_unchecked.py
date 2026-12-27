"""
Patients: a drug whose label couldn't be read is never passed off as "no alerts".
Run: python test_patient_unchecked.py (prints "PATIENT UNCHECKED OK").
"""
import os
import re
import tempfile

os.environ.setdefault("STORAGE_DIR", tempfile.mkdtemp())
for _n in ("TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY", "VOYAGE_API_KEY"):
    os.environ.setdefault(_n, "123:abc")

import patients  # noqa: E402

P = {"id": "a" * 16, "label": "A.S.", "drugs": [{"name": "ibuprofen"}, {"name": "lisinopril"}], "complaints": [], "diagnoses": [],
     "allergies": []}


def test_pdf():
    text = patients.report_text(P, [], None, ["ibuprofen", "lisinopril"])
    assert "NOT CHECKED: ibuprofen, lisinopril. The alerts don't cover them." in text, text
    assert "\nNone.\n" not in text + "\n", text
    assert "don't cover it." in patients.report_text(P, [], None, ["ibuprofen"])
    clean = patients.report_text(P, [], None)
    assert "NOT CHECKED" not in clean and "None." in clean, clean


def test_screen():
    from playwright.sync_api import sync_playwright
    import test_web_start as tws  # its browser path
    js = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "webapp", "app.js"), encoding="utf-8").read()
    fn = re.search(r"function ptUncheckedHtml\(.*?\n}\n", js, re.S).group(0)
    # the green tick only when every drug was checked
    assert 's.unresolved.length ? "" : p.drugs.length ? `<span class="pt-clear">' in js
    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=tws._chromium())
        p = b.new_page()
        run = lambda *a: p.evaluate("([u, n]) => { const ic = () => '', escapeHtml = (s) => s.replace(/</g, '&lt;');" + fn  # noqa: E731
                                    + "return ptUncheckedHtml(u, n); }", list(a))
        assert run([], 3) == ""
        assert "2 of 3 drugs not checked:" in run(["a", "b"], 3) and "only the others" in run(["a", "b"], 3)
        assert "1 of 1 drug not checked:" in run(["<b>"], 1) and "Nothing could be checked" in run(["<b>"], 1)
        assert "<b>" not in run(["<b>"], 1).replace("<strong>", "")
        b.close()


if __name__ == "__main__":
    test_pdf()
    test_screen()
    print("PATIENT UNCHECKED OK")
