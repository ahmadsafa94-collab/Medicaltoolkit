"""
Checks calculators.py against hand-computed or published reference values.
Run directly: python3 test_calculators.py
"""
import datetime

import calculators as c

fails = []


def val(calc, raw, row=0):
    return c.compute(calc, raw)["results"][row][1]


def eq(name, got, want):
    ok = str(got) == str(want)
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got} (want {want})")
    if not ok:
        fails.append(name)


def near(name, got, want, tol):
    ok = abs(float(str(got).replace(",", "")) - want) <= tol
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got} (want ~{want})")
    if not ok:
        fails.append(name)


def raises(name, calc, raw):
    try:
        c.compute(calc, raw)
        print(f"[FAIL] {name}: no error")
        fails.append(name)
    except c.CalcError as e:
        print(f"[PASS] {name}: {e}")


M, F = 0, 1
# every calculator's form is well formed and its category known
for calc in c.catalog():
    assert calc["inputs"], calc["id"]
print(len(c.CALCS), "calculators")

near("eGFR 60M cr1.0", val("egfr", {"age": 60, "sex": M, "cr": 1.0}), 85, 1.5)
near("eGFR 60F cr 88.4 umol", val("egfr", {"age": 60, "sex": F, "cr": 88.4, "cr__unit": 1}), 64, 1.5)
near("CrCl 70M 70kg cr1", val("crcl", {"age": 70, "sex": M, "weight": 70, "cr": 1.0}), 68, 0.6)
near("CrCl 70F 154lb", val("crcl", {"age": 70, "sex": F, "weight": 154.32, "weight__unit": 1, "cr": 1.0}), 58, 0.6)
near("FENa", val("fena", {"pna": 140, "pcr": 2.0, "una": 20, "ucr": 100}), 0.29, 0.01)
near("Corrected Ca", val("corrected_calcium", {"ca": 8.0, "alb": 2.0}), 9.6, 0.01)
near("Corrected Ca SI", val("corrected_calcium", {"ca": 2.0, "ca__unit": 1, "alb": 20, "alb__unit": 1}, 1), 2.40, 0.01)
near("Corrected Na", val("corrected_sodium", {"na": 130, "glu": 600}), 138, 0.01)
near("Corrected Na mmol", val("corrected_sodium", {"na": 130, "glu": 33.3, "glu__unit": 1}), 138, 0.1)
raises("Corrected Na low glucose", "corrected_sodium", {"na": 130, "glu": 80})
near("Anion gap", val("anion_gap", {"na": 140, "cl": 100, "hco3": 10}), 30, 0.01)
near("AG albumin corrected", val("anion_gap", {"na": 140, "cl": 100, "hco3": 10, "alb": 2.0}, 1), 35, 0.01)
near("Delta ratio", val("anion_gap", {"na": 140, "cl": 100, "hco3": 10}, 1), 1.29, 0.01)
near("Osmolality", val("osmolality", {"na": 140, "glu": 90, "bun": 14}), 290, 0.5)
near("Osm gap", val("osmolality", {"na": 140, "glu": 90, "bun": 14, "measured": 320}, 1), 30, 0.5)
near("Free water deficit", val("free_water_deficit", {"weight": 70, "na": 160, "target": 140, "group": 0}), 6.0, 0.01)
eq("Winters", val("winters", {"hco3": 10}), "21-25")
near("Maintenance 25 kg", val("maintenance_fluids", {"weight": 25}), 65, 0.01)

chads = {"age": 76, "sex": F, "chf": False, "htn": True, "dm": True, "stroke": True, "vasc": False}
eq("CHA2DS2-VASc", val("cha2ds2vasc", chads), "7")
eq("CHA2DS2-VASc male 0 is low", c.compute("cha2ds2vasc", {"age": 40, "sex": M})["tone"], "ok")
eq("CHA2DS2-VASc female 1 is low", c.compute("cha2ds2vasc", {"age": 40, "sex": F})["tone"], "ok")
eq("HAS-BLED", val("hasbled", {"h": True, "e": True, "d1": True}), "3")
near("QTc Fridericia", val("qtc", {"qt": 400, "hr": 75, "sex": M}), 431, 1)
near("QTc Bazett", val("qtc", {"qt": 400, "hr": 75, "sex": M}, 1), 447, 1)
eq("HEART", val("heart", {"h": 2, "e": 1, "a": 2, "r": 1, "t": 0}), "6")
raises("HEART incomplete", "heart", {"h": 2})
eq("TIMI", val("timi", {"age": True, "asa": True, "st": True}), "3")
near("LDL", val("ldl", {"tc": 200, "hdl": 50, "tg": 150}), 120, 0.01)
raises("LDL high TG", "ldl", {"tc": 200, "hdl": 50, "tg": 450})
near("MAP", val("map", {"sbp": 120, "dbp": 80}), 93, 0.5)

eq("Wells PE", val("wells_pe", {"dvt": True, "hr": True, "cancer": True}), "5.5")
eq("PERC", val("perc", {}), "0")
eq("Wells DVT", val("wells_dvt", {"cancer": True, "leg": True, "alt": True}), "0")
eq("CURB-65", val("curb65", {"c": True, "age": True, "u": True}), "3")
eq("qSOFA", val("qsofa", {"rr": True, "sbp": True}), "2")
news = {"rr": 22, "spo2": 93, "o2": True, "scale2": False, "sbp": 105, "hr": 112, "avpu": 0, "temp": 38.5}
eq("NEWS2", val("news2", news), "10")   # 2 + 2 + 2 + 1 + 2 + 0 + 1
eq("NEWS2 normal", val("news2", {"rr": 16, "spo2": 98, "sbp": 120, "hr": 70, "avpu": 0, "temp": 37}), "0")
eq("NEWS2 scale 2, 90% on O2", val("news2", {"rr": 16, "spo2": 90, "o2": True, "scale2": True, "sbp": 120, "hr": 70, "avpu": 0, "temp": 37}), "2")
eq("NEWS2 scale 2, 96% on O2", val("news2", {"rr": 16, "spo2": 96, "o2": True, "scale2": True, "sbp": 120, "hr": 70, "avpu": 0, "temp": 37}), "4")
near("A-a gradient", val("aa_gradient", {"pao2": 80, "paco2": 40, "fio2": 21, "patm": 760}), 20, 0.5)
eq("Centor", val("centor", {"exudate": True, "nodes": True, "fever": True, "cough": True, "age": 0}), "5")
eq("Lights exudate", c.compute("lights", {"pp": 4, "sp": 6, "pl": 300, "sl": 200})["tone"], "warn")
eq("Lights transudate", c.compute("lights", {"pp": 2, "sp": 6, "pl": 80, "sl": 200, "uln": 220})["tone"], "ok")

eq("GCS", val("gcs", {"e": 0, "v": 0, "m": 0}), "15")
eq("GCS 3", val("gcs", {"e": 3, "v": 4, "m": 5}), "3")
near("Parkland", val("parkland", {"weight": 70, "tbsa": 30}), 8400, 0.5)
near("Drip mL/h", val("drip_rate", {"volume": 1000, "hours": 8, "factor": 2}), 125, 0.01)
near("Drip gtt", val("drip_rate", {"volume": 1000, "hours": 8, "factor": 2}, 1), 42, 0.5)
eq("Alvarado", val("alvarado", {"migr": True, "tender": True, "wbc": True, "fever": True}), "6")

meld = {"sex": M, "bili": 3.0, "inr": 1.8, "cr": 1.5, "na": 130, "alb": 2.8, "dialysis": False}
near("MELD original", val("meld", meld, 2), 21, 0.5)      # 0.957ln1.5+0.378ln3+1.12ln1.8+0.643 = 2.105
near("MELD-Na", val("meld", meld, 1), 25, 0.5)            # 21 + 1.32*7 - 0.033*21*7 = 25.4
eq("Child-Pugh", val("child_pugh", {"bili": 2.5, "alb": 3.0, "inr": 1.8, "ascites": 1, "enc": 0}), "9")
eq("Child-Pugh SI", val("child_pugh", {"bili": 42.75, "bili__unit": 1, "alb": 30, "alb__unit": 1, "inr": 1.8, "ascites": 1, "enc": 0}), "9")
near("FIB-4", val("fib4", {"age": 60, "ast": 80, "alt": 64, "plt": 150}), 4.0, 0.01)
gbs = {"sex": M, "bun": 30, "hb": 11, "sbp": 95, "hr": 110, "melena": True, "syncope": False, "liver": False, "hf": False}
eq("Blatchford", val("blatchford", gbs), "11")   # 4 + 3 + 2 + 1 + 1
eq("Blatchford urea mmol", val("blatchford", dict(gbs, bun=10.71, bun__unit=1)), "11")
eq("BISAP", val("bisap", {"bun": True, "age": True, "sirs": True}), "3")

eq("ABCD2", val("abcd2", {"age": True, "bp": True, "clin": 0, "dur": 0, "dm": True}), "7")
nih = {k: 0 for k in ["1a", "1b", "1c", "2", "3", "4", "5a", "5b", "6a", "6b", "7", "8", "9", "10", "11"]}
eq("NIHSS 0", val("nihss", nih), "0")
eq("NIHSS", val("nihss", dict(nih, **{"5a": 4, "6a": 4, "9": 3, "4": 2})), "13")

near("Peds dose per dose", val("peds_dose", {"weight": 20, "dose": 15, "basis": 0, "freq": 3}), 300, 0.01)
near("Peds dose per day", val("peds_dose", {"weight": 20, "dose": 90, "basis": 1, "freq": 1}), 900, 0.01)
near("Peds dose mL", val("peds_dose", {"weight": 20, "dose": 15, "basis": 0, "freq": 3, "conc": 24}, 2), 12.5, 0.01)
near("Peds dose capped", val("peds_dose", {"weight": 80, "dose": 15, "basis": 0, "freq": 3, "max_dose": 1000}), 1000, 0.01)
near("Peds weight 4y", val("peds_emergency", {"age": 4}), 16, 0.01)
near("Peds weight 8y", val("peds_emergency", {"age": 8}), 31, 0.01)
near("Peds weight 6mo", val("peds_emergency", {"age": 0.5}), 7, 0.01)
near("Peds cuffed tube 4y", val("peds_emergency", {"age": 4}, 1), 4.5, 0.01)
eq("APGAR", val("apgar", {"a": 1, "p": 2, "g": 2, "t": 2, "r": 2}), "9")

lmp = datetime.date.today() - datetime.timedelta(days=70)
eq("Due date", val("due_date", {"lmp": lmp.isoformat()}), (lmp + datetime.timedelta(days=280)).strftime("%d %b %Y"))
eq("Gestational age", val("due_date", {"lmp": lmp.isoformat()}, 1), "10 weeks 0 days")
raises("Due date future", "due_date", {"lmp": (datetime.date.today() + datetime.timedelta(days=5)).isoformat()})
eq("Bishop", val("bishop", {"dil": 2, "eff": 2, "station": 2, "cons": 2, "pos": 2}), "10")

near("ANC", val("anc", {"wbc": 2.0, "neut": 30, "bands": 5}), 700, 0.5)
eq("4Ts", val("four_ts", {"t1": 0, "t2": 0, "t3": 2, "t4": 0}), "6")
near("Steroid pred 40 -> dex", val("steroid", {"drug": 2, "dose": 40}, 6), 6, 0.01)
near("Steroid pred 40 -> hydrocortisone", val("steroid", {"drug": 2, "dose": 40}, 0), 160, 0.01)
near("HOMA-IR", val("homa_ir", {"glu": 100, "ins": 10}), 2.47, 0.01)
eq("PHQ-9", val("phq9", {f"q{i}": 2 for i in range(1, 10)}), "18")
eq("PHQ-9 q9 flags", c.compute("phq9", dict({f"q{i}": 0 for i in range(1, 9)}, q9=1))["tone"], "bad")
eq("GAD-7", val("gad7", {f"q{i}": 3 for i in range(1, 8)}), "21")
eq("AUDIT-C woman 3 positive", c.compute("auditc", {"sex": F, "q1": 3, "q2": 0, "q3": 0})["tone"], "warn")
eq("AUDIT-C man 3 negative", c.compute("auditc", {"sex": M, "q1": 3, "q2": 0, "q3": 0})["tone"], "ok")
eq("CAGE", val("cage", {"c": True, "g": True}), "2")
near("BMI", val("bmi", {"weight": 70, "height": 175}), 22.9, 0.05)
near("BSA", val("bmi", {"weight": 70, "height": 175}, 1), 1.84, 0.01)
near("IBW 178cm M", val("ibw", {"sex": M, "height": 177.8}), 73, 0.05)
near("Adjusted BW", val("ibw", {"sex": M, "height": 177.8, "weight": 113}, 1), 89, 0.05)
raises("Out of range", "bmi", {"weight": 7000, "height": 175})
raises("Not a number", "bmi", {"weight": "abc", "height": 175})

print("\n%d failure(s)" % len(fails), fails)
raise SystemExit(1 if fails else 0)
