"""
Patients: the alerts come from the app's own drug data (nothing is fetched), fit the patient's own kidney or liver
level, and a drug the app doesn't know is never passed off as "no alerts".
Run: python test_patient_alerts.py (prints "PATIENT ALERTS OK").
"""
import asyncio
import os
import re
import socket
import tempfile

os.environ.setdefault("STORAGE_DIR", tempfile.mkdtemp())
for _n in ("TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY", "VOYAGE_API_KEY"):
    os.environ.setdefault(_n, "123:abc")

import interaction_classes  # noqa: E402
import patient_drug_data as pdd  # noqa: E402
import patients  # noqa: E402

P = {"id": "a" * 16, "label": "A.S.", "drugs": [{"name": "ibuprofen"}, {"name": "lisinopril"}], "complaints": [], "diagnoses": [],
     "allergies": []}


def patient(names, **facts):
    return {**P, "drugs": [{"name": n} for n in names], "age": 72, "sex": "M", "weight": 70, "cr": 1.8, "cr_unit": "mg/dL", **facts}


def alerts(p):
    drugs, unresolved, limited = patients.drug_records(p)
    return {a["key"]: a for a in patients.quick_alerts(p, drugs)}, unresolved, limited


def test_no_network():
    """The whole check, through the web app's own function, with every connection refused."""
    import webapp_api
    real = socket.socket.connect

    def refuse(*a, **k):
        raise AssertionError("the patient check opened a connection")
    socket.socket.connect = refuse
    try:
        p = patient(["metformin", "ibuprofen", "lisinopril", "zzqx"])
        drugs, unresolved, limited = asyncio.run(webapp_api._patient_drugs(p))
        found = {a["key"]: a for a in patients.quick_alerts(p, drugs)}
    finally:
        socket.socket.connect = real
    assert unresolved == ["zzqx"] and limited == [], (unresolved, limited)
    assert found["renal-rule|metformin"]["severity"] == "major", found.keys()
    assert "ix|ibuprofen+lisinopril" in found, found.keys()
    assert "CrCl 15 to 59" in found["renal|lisinopril"]["quote"], found["renal|lisinopril"]


def test_fits_the_level():
    got, _, _ = alerts(patient(["perindopril", "amoxicillin", "rosuvastatin", "nitrofurantoin", "allopurinol"]))  # CrCl 37, eGFR 39
    assert got["renal|perindopril"]["severity"] == "moderate" and "30 mL/min or greater" in got["renal|perindopril"]["quote"]
    assert got["renal|amoxicillin"]["severity"] == "possible"  # advice only below 30
    assert "renal|rosuvastatin" not in got or got["renal|rosuvastatin"]["severity"] == "possible"
    assert got["renal|nitrofurantoin"]["severity"] == "major"  # contraindicated below 60
    assert "greater than 30 to 60" in got["renal|allopurinol"]["quote"]
    got, _, _ = alerts(patient(["perindopril", "metformin", "allopurinol"], cr=4))
    assert got["renal|perindopril"]["severity"] == "major" and "less than 30" in got["renal|perindopril"]["quote"]
    assert got["renal-rule|metformin"]["severity"] == "contraindicated" and "renal|metformin" not in got
    got, _, _ = alerts(patient(["perindopril", "metformin"], cr=0.9))
    assert not [k for k in got if k.startswith("renal")], got
    assert "1.5 mg/dL or greater" in alerts(patient(["apixaban"]))[0]["renal|apixaban"]["quote"]
    # liver: a line for another class is not this patient's
    assert alerts(patient(["apixaban"], cr=None, liver="C"))[0]["hepatic|apixaban"]["severity"] == "major"
    assert alerts(patient(["omeprazole"], cr=None, liver="B"))[0]["hepatic|omeprazole"]["severity"] == "moderate"


def test_ranges():
    r = pdd._kidney_ranges
    assert r("Renal impairment (CrCl 10 mL/min to 30 mL/min): 5 mg once daily") == [(10, 30)]
    assert r("Renal impairment (eGFR less than 30 mL/min/1.73 m(2)): avoid") == [(0, 30)]
    assert r("Renal impairment (CrCl 30 mL/min or greater): 2 mg daily; MAX 8 mg/day")[0][0] == 30
    assert r("Renal impairment: 500 to 2000 mg daily, in patients 12 to 17 years") == []
    assert pdd._liver_classes("Hepatic impairment (moderate or severe; Child-Pugh B or C): avoid") == {"B", "C"}
    assert pdd._liver_classes("Hepatic impairment (mild to moderate): reduce") == {"A", "B"}


def test_other_facts():
    got, _, _ = alerts(patient(["ramipril", "warfarin", "sitagliptin"], age=30, sex="F", cr=None, pregnant=True))
    assert got["pregnancy|ramipril"]["severity"] == "contraindicated" and got["pregnancy|warfarin"]["severity"] == "major"
    assert "pregnancy|sitagliptin" not in got
    got, _, _ = alerts(patient(["tramadol"], age=6, cr=None))
    assert got["age-rule|tramadol"]["severity"] == "contraindicated"
    got, _, _ = alerts(patient(["Augmentin", "ibuprofen"], cr=None, allergies=["penicillin"], diagnoses=["heart failure"]))
    drugs = patients.drug_records(patient(["olanzapine", "clozapine", "diazoxide", "glucagon", "lorazepam"]))[0]
    tags = [interaction_classes.tags(d) for d in drugs]
    assert not any("benzo" in t for t in tags[:2]) and "thiazide" not in tags[2] and "beta_blocker" not in tags[3] and "benzo" in tags[4], tags
    assert "allergy|augmentin|penicillin" in got and "disease|ibuprofen|hf-nsaid" in got, got.keys()


def test_names():
    for name in ("clopidogrel", "perindopril", "Panadol", "paracetamol", "salbutamol", "co-amoxiclav", "Glucophage", "warfarin"):
        d = pdd.get(name, patients.ALIASES.get(name.lower()))
        assert d and d["_full"], name
    assert pdd.get("zzqx") is None


def test_pdf():
    text = patients.report_text(P, [], None, ["ibuprofen", "lisinopril"])
    assert "NOT CHECKED: ibuprofen, lisinopril. The alerts don't cover them." in text, text
    assert "\nNone.\n" not in text + "\n", text
    assert "don't cover it." in patients.report_text(P, [], None, ["ibuprofen"])
    assert "INTERACTIONS ONLY: ibuprofen." in patients.report_text(P, [], None, [], ["ibuprofen"])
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
    for t in (test_no_network, test_fits_the_level, test_ranges, test_other_facts, test_names, test_pdf, test_screen):
        t()
    print("PATIENT ALERTS OK")
