"""
Clinical calculators for the mini app (Drugs > Calculators).

One registry: each calculator is described as data (its inputs, units,
options) plus a compute function, so the mini app draws every form from
catalog() and the answers come from compute() -- the formulas live in one
place, on the server, where test_calculators.py checks them.

Same rule as clinical_calc.py and renal_calc.py (whose formulas are reused
here): published, standard formulas and published score bands only. An
interpretation is the band the score's own publication gives, never a
generated judgment. Scores are for trained clinicians and do not replace
clinical judgment.

Inputs
  num     a number, in a base unit; `units` offers alternatives, each with
          the factor that turns a value in it into the base unit
  check   a yes/no item (for scores: its points)
  choice  one of several options; the client sends the option's index
  date    a calendar date (YYYY-MM-DD)

A compute function gets the validated values (numbers in base units, bools,
the chosen option's value, datetime.date) and returns
  {"results": [[label, value, unit], ...], "interpretation": str,
   "tone": "ok" | "warn" | "bad" | "info", "notes": [str, ...]}
"""

import datetime
import math

import clinical_calc as cc
import renal_calc


class CalcError(ValueError):
    """A missing, non-numeric or implausible input. The message is shown to the user."""


# ---------------------------------------------------------------------------
# Units: (label, factor to the base unit, which is always the first)
# ---------------------------------------------------------------------------
U_CREAT = [("mg/dL", 1), ("µmol/L", 1 / 88.4)]
U_BILI = [("mg/dL", 1), ("µmol/L", 1 / 17.1)]
U_GLUCOSE = [("mg/dL", 1), ("mmol/L", 18.016)]
U_BUN = [("BUN mg/dL", 1), ("Urea mmol/L", 2.801)]
U_CALCIUM = [("mg/dL", 1), ("mmol/L", 4.008)]
U_ALBUMIN = [("g/dL", 1), ("g/L", 0.1)]
U_HB = [("g/dL", 1), ("g/L", 0.1)]
U_CHOL = [("mg/dL", 1), ("mmol/L", 38.67)]
U_TG = [("mg/dL", 1), ("mmol/L", 88.57)]
U_WEIGHT = [("kg", 1), ("lb", 0.45359237)]
U_HEIGHT = [("cm", 1), ("in", 2.54)]
U_PRESSURE = [("mmHg", 1), ("kPa", 7.50062)]


# ---------------------------------------------------------------------------
# Input builders
# ---------------------------------------------------------------------------

def num(key, label, lo, hi, unit=None, units=None, optional=False, hint=None, default=None):
    return {
        "key": key, "label": label, "type": "num", "min": lo, "max": hi, "unit": unit, "units": units,
        "optional": optional, "hint": hint, "default": default,
    }


def check(key, label, points=1, hint=None):
    return {"key": key, "label": label, "type": "check", "points": points, "hint": hint}


def choice(key, label, options, default=None, hint=None):
    """options: [(label, value), ...]. default: index of the option chosen at the start (None = must pick)."""
    return {"key": key, "label": label, "type": "choice", "options": options, "default": default, "hint": hint}


def date(key, label, hint=None):
    return {"key": key, "label": label, "type": "date", "hint": hint}


SEX = choice("sex", "Sex", [("Male", "M"), ("Female", "F")])


def _f(x: float, digits: int = 1) -> str:
    """A number for display: fixed decimals, no trailing '.0' noise on whole numbers."""
    s = f"{x:.{digits}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def _out(results, interpretation="", tone="info", notes=()):
    return {"results": [list(r) for r in results], "interpretation": interpretation, "tone": tone, "notes": list(notes)}


def _band(score, bands):
    """bands: [(upper bound inclusive, text, tone), ...] in rising order; the last one catches everything."""
    for upper, text, tone in bands:
        if score <= upper:
            return text, tone
    return bands[-1][1], bands[-1][2]


CALCS: dict[str, dict] = {}
CATEGORIES = [
    "Kidney & electrolytes", "Cardiology", "Lungs & critical care", "Emergency", "Liver & GI", "Neurology",
    "Pediatrics", "Obstetrics", "Hematology", "Endocrine", "Psychiatry", "Body & dosing",
]


def register(calc_id, name, category, about, inputs, fn, ref, keywords=""):
    assert category in CATEGORIES, category
    assert calc_id not in CALCS, calc_id
    CALCS[calc_id] = {
        "id": calc_id, "name": name, "category": category, "about": about, "inputs": inputs, "fn": fn,
        "ref": ref, "keywords": keywords,
    }


def score(calc_id, name, category, about, inputs, bands, ref, keywords="", notes=(), unit="points"):
    """A score that is the sum of its ticked items and chosen options."""

    def fn(v):
        total = 0
        for i in inputs:
            if i["type"] == "check":
                total += i["points"] if v[i["key"]] else 0
            elif i["type"] == "choice":
                total += v[i["key"]]
        text, tone = _band(total, bands)
        return _out([(name, _f(total), unit)], text, tone, notes)

    register(calc_id, name, category, about, inputs, fn, ref, keywords)
    CALCS[calc_id].update(bands=bands, notes=list(notes))   # for the website's calculator pages (build_topics.py)


# ===========================================================================
# Kidney & electrolytes
# ===========================================================================

def _egfr(v):
    egfr = renal_calc.calculate_egfr_ckdepi_2021(v["age"], v["sex"], v["cr"])
    tone = "ok" if egfr >= 60 else "warn" if egfr >= 30 else "bad"
    return _out([("eGFR", _f(egfr, 0), "mL/min/1.73 m²")], "CKD stage " + renal_calc.ckd_egfr_stage(egfr), tone,
                ["Staging CKD also needs albuminuria and a duration of 3 months or more.",
                 "Not valid when creatinine is changing quickly (acute kidney injury)."])


register("egfr", "eGFR (CKD-EPI 2021)", "Kidney & electrolytes", "Kidney function from creatinine, age and sex (race-free).",
         [num("age", "Age", 18, 120, "years"), SEX, num("cr", "Serum creatinine", 0.1, 25, units=U_CREAT)],
         _egfr, "Inker LA et al. N Engl J Med 2021;385:1737.", "gfr ckd kidney renal creatinine")


def _crcl(v):
    crcl = renal_calc.calculate_crcl_cockcroft_gault(v["age"], v["sex"], v["weight"], v["cr"])
    results = [("Creatinine clearance (actual weight)", _f(crcl, 0), "mL/min")]
    notes = ["Most drug labels' renal dose adjustments are based on this formula."]
    if v.get("height") is not None:
        ibw = _ibw(v["sex"], v["height"])
        if v["weight"] > 1.2 * ibw:
            adj = ibw + 0.4 * (v["weight"] - ibw)
            crcl_adj = renal_calc.calculate_crcl_cockcroft_gault(v["age"], v["sex"], adj, v["cr"])
            results.append(("With adjusted body weight", _f(crcl_adj, 0), "mL/min"))
            notes.append("Weight is more than 120% of ideal: the adjusted-weight value is often preferred for dosing.")
        elif v["weight"] > ibw:
            crcl_ibw = renal_calc.calculate_crcl_cockcroft_gault(v["age"], v["sex"], ibw, v["cr"])
            results.append(("With ideal body weight", _f(crcl_ibw, 0), "mL/min"))
    tone = "ok" if crcl >= 60 else "warn" if crcl >= 30 else "bad"
    return _out(results, "Kidney function: " + renal_calc.crcl_category(crcl), tone, notes)


register("crcl", "Creatinine clearance (Cockcroft-Gault)", "Kidney & electrolytes", "For renal dose adjustment of drugs.",
         [num("age", "Age", 18, 120, "years"), SEX, num("weight", "Weight", 20, 400, units=U_WEIGHT),
          num("cr", "Serum creatinine", 0.1, 25, units=U_CREAT),
          num("height", "Height", 100, 250, units=U_HEIGHT, optional=True, hint="Optional: adds ideal / adjusted weight values")],
         _crcl, "Cockcroft DW, Gault MH. Nephron 1976;16:31.", "crcl renal dosing kidney")


def _fena(v):
    fena = (v["una"] * v["pcr"]) / (v["pna"] * v["ucr"]) * 100
    if fena < 1:
        text, tone = "Below 1%: suggests a prerenal cause", "info"
    elif fena <= 2:
        text, tone = "1-2%: indeterminate", "warn"
    else:
        text, tone = "Above 2%: suggests an intrinsic cause (e.g. acute tubular necrosis)", "warn"
    return _out([("FENa", _f(fena, 2), "%")], text, tone,
                ["Unreliable on diuretics (use FEUrea) and in chronic kidney disease."])


register("fena", "Fractional excretion of sodium (FENa)", "Kidney & electrolytes", "Prerenal versus intrinsic acute kidney injury.",
         [num("pna", "Serum sodium", 100, 180, "mmol/L"), num("pcr", "Serum creatinine", 0.1, 25, units=U_CREAT),
          num("una", "Urine sodium", 1, 300, "mmol/L"),
          num("ucr", "Urine creatinine", 1, 600, units=[("mg/dL", 1), ("µmol/L", 1 / 88.4), ("mmol/L", 1000 / 88.4)])],
         _fena, "Espinel CH. JAMA 1976;236:579.", "aki prerenal atn urine")


def _corr_ca(v):
    ca = cc.corrected_calcium(v["ca"], v["alb"])
    if ca < 8.5:
        text, tone = "Below the usual range (8.5-10.5 mg/dL)", "warn"
    elif ca <= 10.5:
        text, tone = "Within the usual range (8.5-10.5 mg/dL)", "ok"
    else:
        text, tone = "Above the usual range (8.5-10.5 mg/dL)", "warn"
    return _out([("Corrected calcium", _f(ca, 2), "mg/dL"), ("", _f(ca / 4.008, 2), "mmol/L")], text, tone,
                ["Ionized calcium is more reliable when available, especially in critical illness."])


register("corrected_calcium", "Corrected calcium", "Kidney & electrolytes", "Calcium adjusted for a low albumin.",
         [num("ca", "Serum calcium", 3, 20, units=U_CALCIUM), num("alb", "Serum albumin", 0.5, 6, units=U_ALBUMIN)],
         _corr_ca, "Payne RB et al. Br Med J 1973;4:643.", "albumin hypocalcemia hypercalcemia")


def _corr_na(v):
    if v["glu"] < 100:
        raise CalcError("This correction is for high glucose (100 mg/dL / 5.6 mmol/L or more).")
    katz = cc.corrected_sodium_katz(v["na"], v["glu"])
    hillier = cc.corrected_sodium_hillier(v["na"], v["glu"])
    return _out([("Corrected sodium (factor 1.6, Katz)", _f(katz, 1), "mmol/L"),
                 ("Corrected sodium (factor 2.4, Hillier)", _f(hillier, 1), "mmol/L")],
                "", "info", ["The 2.4 factor fits better when glucose is above 400 mg/dL (22 mmol/L)."])


register("corrected_sodium", "Corrected sodium (hyperglycemia)", "Kidney & electrolytes", "Sodium adjusted for a high glucose.",
         [num("na", "Serum sodium", 100, 180, "mmol/L"), num("glu", "Glucose", 20, 2000, units=U_GLUCOSE)],
         _corr_na, "Katz MA. N Engl J Med 1973;289:843. Hillier TA et al. Am J Med 1999;106:399.", "dka hhs hyponatremia")


def _anion_gap(v):
    ag = cc.anion_gap(v["na"], v["cl"], v["hco3"])
    results = [("Anion gap", _f(ag, 1), "mmol/L")]
    shown = ag
    notes = ["Normal is about 4-12 mmol/L (without potassium); check your laboratory's range."]
    if v.get("alb") is not None:
        shown = cc.corrected_anion_gap(ag, v["alb"])
        results.append(("Albumin-corrected anion gap", _f(shown, 1), "mmol/L"))
    if shown > 12 and v["hco3"] < 24:
        ratio = (shown - 12) / (24 - v["hco3"])
        results.append(("Delta ratio", _f(ratio, 2), ""))
        notes.append("Delta ratio: below 0.4 normal-gap acidosis; 0.4-0.8 mixed; 1-2 pure high-gap acidosis; "
                     "above 2 high-gap acidosis with a metabolic alkalosis.")
    text, tone = ("High anion gap", "warn") if shown > 12 else ("Not raised", "ok")
    return _out(results, text, tone, notes)


register("anion_gap", "Anion gap", "Kidney & electrolytes", "With albumin correction and delta ratio.",
         [num("na", "Sodium", 100, 180, "mmol/L"), num("cl", "Chloride", 60, 140, "mmol/L"),
          num("hco3", "Bicarbonate", 2, 50, "mmol/L"),
          num("alb", "Albumin", 0.5, 6, units=U_ALBUMIN, optional=True, hint="Optional: corrects the gap for low albumin")],
         _anion_gap, "Figge J et al. Crit Care Med 1998;26:1807 (albumin correction).", "acidosis metabolic delta")


def _osm(v):
    calc = 2 * v["na"] + v["glu"] / 18 + v["bun"] / 2.8
    results = [("Calculated osmolality", _f(calc, 0), "mOsm/kg")]
    text, tone = "Normal is about 275-295 mOsm/kg", "info"
    if v.get("measured") is not None:
        gap = v["measured"] - calc
        results.append(("Osmolar gap", _f(gap, 0), "mOsm/kg"))
        if gap > 10:
            text, tone = "Osmolar gap above 10: consider toxic alcohols, ethanol, mannitol, ketoacidosis", "warn"
        else:
            text, tone = "Osmolar gap not raised (10 or less)", "ok"
    return _out(results, text, tone)


register("osmolality", "Serum osmolality & osmolar gap", "Kidney & electrolytes", "2 x Na + glucose/18 + BUN/2.8.",
         [num("na", "Sodium", 100, 180, "mmol/L"), num("glu", "Glucose", 20, 2000, units=U_GLUCOSE),
          num("bun", "Urea nitrogen", 1, 300, units=U_BUN),
          num("measured", "Measured osmolality", 200, 500, "mOsm/kg", optional=True, hint="Optional: gives the osmolar gap")],
         _osm, "Standard formula (Smithline N, Gardner KD. JAMA 1976;236:1594).", "osmolar gap toxic alcohol methanol")


def _fwd(v):
    if v["na"] <= v["target"]:
        raise CalcError("The serum sodium must be above the target sodium.")
    tbw = v["weight"] * v["group"]
    deficit = tbw * (v["na"] / v["target"] - 1)
    return _out([("Free water deficit", _f(deficit, 1), "L"), ("Total body water used", _f(tbw, 1), "L")], "", "info",
                ["Correct chronic hypernatremia slowly: no more than about 10-12 mmol/L in 24 hours.",
                 "Add ongoing losses to the replacement."])


register("free_water_deficit", "Free water deficit", "Kidney & electrolytes", "Water needed to correct hypernatremia.",
         [num("weight", "Weight", 2, 400, units=U_WEIGHT), num("na", "Serum sodium", 120, 200, "mmol/L"),
          num("target", "Target sodium", 130, 150, "mmol/L", default=140),
          choice("group", "Patient", [("Adult man (60% water)", 0.6), ("Adult woman (50%)", 0.5), ("Elderly man (50%)", 0.5),
                                      ("Elderly woman (45%)", 0.45), ("Child (60%)", 0.6)])],
         _fwd, "Adrogué HJ, Madias NE. N Engl J Med 2000;342:1493.", "hypernatremia water")


def _winters(v):
    expected = 1.5 * v["hco3"] + 8
    results = [("Expected pCO₂", f"{_f(expected - 2, 0)}-{_f(expected + 2, 0)}", "mmHg")]
    text, tone = "", "info"
    if v.get("pco2") is not None:
        if v["pco2"] > expected + 2:
            text, tone = "Measured pCO₂ is higher: an added respiratory acidosis", "warn"
        elif v["pco2"] < expected - 2:
            text, tone = "Measured pCO₂ is lower: an added respiratory alkalosis", "warn"
        else:
            text, tone = "Measured pCO₂ matches: appropriate respiratory compensation", "ok"
    return _out(results, text, tone, ["For metabolic acidosis only."])


register("winters", "Winter's formula", "Kidney & electrolytes", "Expected pCO₂ in metabolic acidosis.",
         [num("hco3", "Bicarbonate", 2, 24, "mmol/L"),
          num("pco2", "Measured pCO₂", 8, 120, units=U_PRESSURE, optional=True, hint="Optional: to compare")],
         _winters, "Albert MS, Dell RB, Winters RW. Ann Intern Med 1967;66:312.", "compensation abg acid base")


def _maint(v):
    rate = cc.maintenance_fluid_rate_ml_per_hr(v["weight"])
    return _out([("Maintenance rate", _f(rate, 0), "mL/hour"), ("Per day", _f(rate * 24, 0), "mL/24 h")], "", "info",
                ["Holliday-Segar 4-2-1 rule. Not for newborns, and reduce in renal or cardiac failure.",
                 "For adults many units cap maintenance at about 100-120 mL/hour."])


register("maintenance_fluids", "Maintenance IV fluids (4-2-1)", "Pediatrics", "Hourly maintenance fluid from weight.",
         [num("weight", "Weight", 1, 200, units=U_WEIGHT)],
         _maint, "Holliday MA, Segar WE. Pediatrics 1957;19:823.", "fluids holliday segar children")


# ===========================================================================
# Cardiology
# ===========================================================================

def _chads(v):
    s = cc.cha2ds2_vasc_score(v["chf"], v["htn"], v["age"], v["dm"], v["stroke"], v["vasc"], v["sex"] == "F")
    male = v["sex"] == "M"
    if (male and s == 0) or (not male and s == 1):
        text, tone = "Low risk: anticoagulation is not recommended", "ok"
    elif (male and s == 1) or (not male and s == 2):
        text, tone = "Intermediate: anticoagulation should be considered", "warn"
    else:
        text, tone = "Anticoagulation is recommended", "bad"
    return _out([("CHA₂DS₂-VASc", str(s), "points")], text, tone,
                ["For non-valvular atrial fibrillation. Weigh against bleeding risk (HAS-BLED)."])


register("cha2ds2vasc", "CHA₂DS₂-VASc", "Cardiology", "Stroke risk in atrial fibrillation.",
         [num("age", "Age", 18, 120, "years"), SEX,
          check("chf", "Congestive heart failure / LV dysfunction"), check("htn", "Hypertension"),
          check("dm", "Diabetes mellitus"), check("stroke", "Stroke, TIA or thromboembolism", 2),
          check("vasc", "Vascular disease (prior MI, peripheral artery disease, aortic plaque)")],
         _chads, "Lip GYH et al. Chest 2010;137:263. ESC atrial fibrillation guidelines 2020.", "af afib stroke anticoagulation chads")

score("hasbled", "HAS-BLED", "Cardiology", "Bleeding risk on anticoagulation for atrial fibrillation.",
      [check("h", "Hypertension, uncontrolled (systolic above 160 mmHg)"),
       check("a1", "Abnormal renal function (dialysis, transplant, creatinine above 2.26 mg/dL / 200 µmol/L)"),
       check("a2", "Abnormal liver function (cirrhosis, or bilirubin above 2x / AST-ALT above 3x normal)"),
       check("s", "Stroke history"), check("b", "Prior major bleeding or predisposition to bleeding"),
       check("l", "Labile INR (time in range below 60%)"), check("e", "Age above 65"),
       check("d1", "Drugs: antiplatelet agents or NSAIDs"), check("d2", "Alcohol: 8 or more drinks a week")],
      [(1, "Low bleeding risk", "ok"), (2, "Moderate bleeding risk", "warn"),
       (9, "High bleeding risk: correct the modifiable factors and review more often", "bad")],
      "Pisters R et al. Chest 2010;138:1093.", "bleeding anticoagulation af warfarin",
      ["A high score is a reason to fix modifiable risks, not by itself a reason to withhold anticoagulation."])


def _qtc(v):
    baz = cc.qtc_bazett(v["qt"], v["hr"])
    fri = cc.qtc_fridericia(v["qt"], v["hr"])
    limit = 460 if v["sex"] == "F" else 450
    if fri > 500 or baz > 500:
        text, tone = "Above 500 ms: high risk of torsades de pointes", "bad"
    elif fri > limit:
        text, tone = f"Prolonged (above {limit} ms)", "warn"
    else:
        text, tone = f"Not prolonged ({limit} ms or less)", "ok"
    return _out([("QTc (Fridericia)", _f(fri, 0), "ms"), ("QTc (Bazett)", _f(baz, 0), "ms")], text, tone,
                ["Bazett over-corrects at fast heart rates and under-corrects at slow ones; Fridericia is preferred outside 60-100/min."])


register("qtc", "Corrected QT (QTc)", "Cardiology", "Bazett and Fridericia.",
         [num("qt", "QT interval", 200, 800, "ms"), num("hr", "Heart rate", 30, 250, "/min"), SEX],
         _qtc, "Bazett HC. Heart 1920;7:353. Fridericia LS. Acta Med Scand 1920;53:469.", "qt ecg torsades")

score("heart", "HEART score", "Cardiology", "Chest pain in the emergency department: risk of a major cardiac event.",
      [choice("h", "History", [("Slightly suspicious", 0), ("Moderately suspicious", 1), ("Highly suspicious", 2)]),
       choice("e", "ECG", [("Normal", 0), ("Non-specific repolarization changes", 1), ("Significant ST deviation", 2)]),
       choice("a", "Age", [("Under 45", 0), ("45-64", 1), ("65 or older", 2)]),
       choice("r", "Risk factors", [("None", 0), ("1-2 risk factors", 1), ("3 or more, or known atherosclerotic disease", 2)],
              hint="Hypertension, high cholesterol, diabetes, obesity (BMI above 30), smoking, family history"),
       choice("t", "Initial troponin", [("Normal limit or below", 0), ("1-3 times the normal limit", 1), ("More than 3 times", 2)])],
      [(3, "Low risk (about 1-2% major adverse cardiac events at 6 weeks): early discharge can be considered", "ok"),
       (6, "Moderate risk (about 12-17%): admit for observation and further testing", "warn"),
       (10, "High risk (about 50-65%): early invasive strategy", "bad")],
      "Six AJ et al. Neth Heart J 2008;16:191. Backus BE et al. Int J Cardiol 2013;168:2153.", "chest pain acs mace")

score("timi", "TIMI risk score (UA/NSTEMI)", "Cardiology", "Risk in unstable angina / non-ST-elevation MI.",
      [check("age", "Age 65 or older"), check("rf", "3 or more risk factors for coronary disease",
                                             hint="Family history, hypertension, high cholesterol, diabetes, current smoking"),
       check("cad", "Known coronary stenosis of 50% or more"), check("asa", "Aspirin use in the past 7 days"),
       check("angina", "Severe angina: 2 or more episodes in 24 hours"), check("st", "ST deviation of 0.5 mm or more"),
       check("marker", "Raised cardiac markers")],
      [(2, "Low risk (about 5-8% death, MI or urgent revascularization at 14 days)", "ok"),
       (4, "Intermediate risk (about 13-20%)", "warn"), (7, "High risk (about 26-41%)", "bad")],
      "Antman EM et al. JAMA 2000;284:835.", "acs nstemi unstable angina")


def _ldl(v):
    if v["tg"] > 400:
        raise CalcError("Not valid when triglycerides are above 400 mg/dL (4.5 mmol/L): measure LDL directly.")
    ldl = v["tc"] - v["hdl"] - v["tg"] / 5
    if ldl < 0:
        raise CalcError("These values give a negative LDL: please check them.")
    return _out([("LDL cholesterol", _f(ldl, 0), "mg/dL"), ("", _f(ldl / 38.67, 2), "mmol/L"),
                 ("Non-HDL cholesterol", _f(v["tc"] - v["hdl"], 0), "mg/dL")], "", "info",
                ["Needs a fasting sample; less accurate when LDL is below 70 mg/dL."])


register("ldl", "LDL cholesterol (Friedewald)", "Cardiology", "Calculated LDL from a lipid panel.",
         [num("tc", "Total cholesterol", 50, 1000, units=U_CHOL), num("hdl", "HDL cholesterol", 5, 200, units=U_CHOL),
          num("tg", "Triglycerides", 10, 3000, units=U_TG)],
         _ldl, "Friedewald WT et al. Clin Chem 1972;18:499.", "lipids cholesterol")


def _map(v):
    if v["dbp"] >= v["sbp"]:
        raise CalcError("Diastolic pressure must be below systolic pressure.")
    m = (v["sbp"] + 2 * v["dbp"]) / 3
    text, tone = ("Below 65 mmHg: organ perfusion may be inadequate", "bad") if m < 65 else ("65 mmHg or above", "ok")
    return _out([("Mean arterial pressure", _f(m, 0), "mmHg"), ("Pulse pressure", _f(v["sbp"] - v["dbp"], 0), "mmHg")], text, tone)


register("map", "Mean arterial pressure", "Cardiology", "MAP and pulse pressure.",
         [num("sbp", "Systolic pressure", 30, 300, "mmHg"), num("dbp", "Diastolic pressure", 10, 200, "mmHg")],
         _map, "Standard formula: (systolic + 2 x diastolic) / 3.", "blood pressure perfusion")


# ===========================================================================
# Lungs & critical care
# ===========================================================================

def _wells_pe(v):
    s = cc.wells_pe_score(v["dvt"], v["likely"], v["hr"], v["immob"], v["prior"], v["hemo"], v["cancer"])
    tone = "ok" if s <= 4 else "bad"
    return _out([("Wells' score (PE)", _f(s, 1), "points")], cc.wells_pe_interpretation(s), tone,
                ["PE unlikely (4 or less): a negative D-dimer rules it out. PE likely: go to CT pulmonary angiography."])


register("wells_pe", "Wells' criteria for pulmonary embolism", "Lungs & critical care", "Pre-test probability of PE.",
         [check("dvt", "Clinical signs and symptoms of DVT", 3), check("likely", "PE is the most likely diagnosis", 3),
          check("hr", "Heart rate above 100/min", 1.5),
          check("immob", "Immobilization for 3+ days, or surgery in the past 4 weeks", 1.5),
          check("prior", "Previous DVT or PE", 1.5), check("hemo", "Hemoptysis", 1),
          check("cancer", "Malignancy (treated within 6 months, or palliative)", 1)],
         _wells_pe, "Wells PS et al. Thromb Haemost 2000;83:416.", "pe embolism dvt d-dimer")

score("perc", "PERC rule", "Lungs & critical care", "Rules out PE without testing when pre-test probability is low.",
      [check("age", "Age 50 or older"), check("hr", "Heart rate 100/min or more"),
       check("sat", "Oxygen saturation below 95% on room air"), check("leg", "Unilateral leg swelling"),
       check("hemo", "Hemoptysis"), check("surg", "Surgery or trauma in the past 4 weeks"),
       check("prior", "Previous DVT or PE"), check("hormone", "Estrogen / hormone use")],
      [(0, "PERC negative: no further testing needed if the clinical pre-test probability is low (below 15%)", "ok"),
       (8, "PERC positive: PE cannot be ruled out by this rule; consider D-dimer or imaging", "warn")],
      "Kline JA et al. J Thromb Haemost 2004;2:1247.", "pe embolism rule out", unit="criteria")


def _wells_dvt(v):
    s = cc.wells_dvt_score(v["cancer"], v["paralysis"], v["bed"], v["tender"], v["leg"], v["calf"], v["edema"],
                           v["veins"], v["prior"], v["alt"])
    tone = "ok" if s < 2 else "bad"
    return _out([("Wells' score (DVT)", str(s), "points")], cc.wells_dvt_interpretation(s), tone,
                ["DVT unlikely: a negative D-dimer rules it out. DVT likely: compression ultrasound."])


register("wells_dvt", "Wells' criteria for DVT", "Lungs & critical care", "Pre-test probability of deep vein thrombosis.",
         [check("cancer", "Active cancer (treatment within 6 months, or palliative)"),
          check("paralysis", "Paralysis, paresis or recent plaster cast of the leg"),
          check("bed", "Bedridden 3+ days, or major surgery within 12 weeks"),
          check("tender", "Localized tenderness along the deep veins"), check("leg", "Entire leg swollen"),
          check("calf", "Calf swelling more than 3 cm compared with the other leg"),
          check("edema", "Pitting edema, only in the symptomatic leg"), check("veins", "Collateral superficial veins (non-varicose)"),
          check("prior", "Previously documented DVT"), check("alt", "Alternative diagnosis at least as likely as DVT", -2)],
         _wells_dvt, "Wells PS et al. N Engl J Med 2003;349:1227.", "dvt thrombosis leg d-dimer")

score("curb65", "CURB-65", "Lungs & critical care", "Severity of community-acquired pneumonia.",
      [check("c", "Confusion (new)"), check("u", "Urea above 7 mmol/L (BUN above 19 mg/dL)"),
       check("r", "Respiratory rate 30/min or more"),
       check("b", "Blood pressure: systolic below 90 or diastolic 60 mmHg or less"), check("age", "Age 65 or older")],
      [(1, "Low severity (mortality below 3%): home treatment is usually suitable", "ok"),
       (2, "Moderate severity (about 9%): consider hospital admission", "warn"),
       (5, "High severity (15-40%): hospital; consider intensive care for 4-5", "bad")],
      "Lim WS et al. Thorax 2003;58:377.", "pneumonia cap severity")

score("qsofa", "qSOFA", "Lungs & critical care", "Bedside prompt for sepsis with poor outcome.",
      [check("rr", "Respiratory rate 22/min or more"), check("ms", "Altered mentation (GCS below 15)"),
       check("sbp", "Systolic blood pressure 100 mmHg or less")],
      [(1, "Not high risk by qSOFA; it does not rule out sepsis", "ok"),
       (3, "2 or more: higher risk of poor outcome; assess for organ dysfunction (SOFA)", "bad")],
      "Seymour CW et al. JAMA 2016;315:762.", "sepsis", ["Low sensitivity: not recommended as the only sepsis screen."])

score("sirs", "SIRS criteria", "Lungs & critical care", "Systemic inflammatory response syndrome.",
      [check("t", "Temperature above 38 °C or below 36 °C"), check("hr", "Heart rate above 90/min"),
       check("rr", "Respiratory rate above 20/min, or PaCO₂ below 32 mmHg"),
       check("wbc", "White cells above 12,000 or below 4,000 /µL, or more than 10% bands")],
      [(1, "SIRS criteria not met", "ok"), (4, "SIRS: 2 or more criteria met", "warn")],
      "Bone RC et al. Chest 1992;101:1644.", "sepsis inflammatory", unit="criteria")


def _news2(v):
    parts = []
    rr = v["rr"]
    parts.append(3 if rr <= 8 else 1 if rr <= 11 else 0 if rr <= 20 else 2 if rr <= 24 else 3)
    sat, on_o2 = v["spo2"], v["o2"]
    if v["scale2"]:
        if sat <= 83:
            parts.append(3)
        elif sat <= 85:
            parts.append(2)
        elif sat <= 87:
            parts.append(1)
        elif sat <= 92 or not on_o2:
            parts.append(0)
        else:
            parts.append(1 if sat <= 94 else 2 if sat <= 96 else 3)
    else:
        parts.append(3 if sat <= 91 else 2 if sat <= 93 else 1 if sat <= 95 else 0)
    parts.append(2 if on_o2 else 0)
    sbp = v["sbp"]
    parts.append(3 if sbp <= 90 else 2 if sbp <= 100 else 1 if sbp <= 110 else 0 if sbp <= 219 else 3)
    hr = v["hr"]
    parts.append(3 if hr <= 40 else 1 if hr <= 50 else 0 if hr <= 90 else 1 if hr <= 110 else 2 if hr <= 130 else 3)
    parts.append(v["avpu"])
    t = v["temp"]
    parts.append(3 if t <= 35.0 else 1 if t <= 36.0 else 0 if t <= 38.0 else 1 if t <= 39.0 else 2)
    total = sum(parts)
    if total >= 7:
        text, tone = "High risk: emergency assessment by a critical-care-competent team", "bad"
    elif total >= 5:
        text, tone = "Medium risk: urgent review by a clinician skilled in acute illness", "warn"
    elif 3 in parts:
        text, tone = "Low-medium risk (one parameter scores 3): urgent ward review", "warn"
    elif total >= 1:
        text, tone = "Low risk: monitor at least every 4-6 hours", "ok"
    else:
        text, tone = "Low risk: routine monitoring (at least every 12 hours)", "ok"
    return _out([("NEWS2", str(total), "points")], text, tone)


register("news2", "NEWS2", "Lungs & critical care", "National Early Warning Score for acute deterioration.",
         [num("rr", "Respiratory rate", 0, 80, "/min"), num("spo2", "Oxygen saturation", 50, 100, "%"),
          check("o2", "On supplemental oxygen", 0),
          check("scale2", "Use SpO₂ scale 2 (target 88-92%, hypercapnic respiratory failure)", 0),
          num("sbp", "Systolic blood pressure", 30, 300, "mmHg"), num("hr", "Pulse", 10, 250, "/min"),
          choice("avpu", "Consciousness", [("Alert", 0), ("New confusion, or responds only to voice / pain, or unresponsive", 3)]),
          num("temp", "Temperature", 30, 43, "°C")],
         _news2, "Royal College of Physicians. National Early Warning Score (NEWS) 2. London: RCP, 2017.", "early warning deterioration")


def _aa(v):
    fio2 = v["fio2"] / 100
    pao2_alv = fio2 * (v["patm"] - 47) - v["paco2"] / 0.8
    grad = pao2_alv - v["pao2"]
    results = [("A-a gradient", _f(grad, 0), "mmHg"), ("Alveolar pO₂", _f(pao2_alv, 0), "mmHg"),
               ("PaO₂ / FiO₂", _f(v["pao2"] / fio2, 0), "mmHg")]
    text, tone = "", "info"
    if v.get("age") is not None:
        expected = v["age"] / 4 + 4
        results.append(("Expected for age (on room air)", _f(expected, 0), "mmHg"))
        if abs(v["fio2"] - 21) < 0.5:
            text, tone = ("Raised: V/Q mismatch, shunt or diffusion problem", "warn") if grad > expected else \
                         ("Normal: hypoxemia, if present, is from hypoventilation or low inspired oxygen", "ok")
    return _out(results, text, tone, ["The expected value for age applies on room air only."])


register("aa_gradient", "A-a gradient", "Lungs & critical care", "Alveolar-arterial oxygen gradient and P/F ratio.",
         [num("pao2", "PaO₂", 20, 700, units=U_PRESSURE), num("paco2", "PaCO₂", 8, 150, units=U_PRESSURE),
          num("fio2", "FiO₂", 21, 100, "%", default=21), num("patm", "Atmospheric pressure", 400, 800, "mmHg", default=760),
          num("age", "Age", 0, 120, "years", optional=True, hint="Optional: gives the expected gradient")],
         _aa, "Alveolar gas equation. Mellemgaard K. Acta Physiol Scand 1966;67:10 (age estimate).", "abg hypoxemia oxygen pf ratio")

score("centor", "Centor score (McIsaac)", "Lungs & critical care", "Likelihood of streptococcal pharyngitis.",
      [check("exudate", "Tonsillar exudate or swelling"), check("nodes", "Tender or swollen anterior cervical nodes"),
       check("fever", "Temperature above 38 °C"), check("cough", "No cough"),
       choice("age", "Age", [("3-14 years", 1), ("15-44 years", 0), ("45 or older", -1)])],
      [(1, "Low likelihood (about 1-10%): no testing or antibiotics", "ok"),
       (3, "Intermediate (about 11-35%): rapid antigen test or culture", "warn"),
       (5, "High (about 51-53%): test, or consider empiric antibiotics", "bad")],
      "McIsaac WJ et al. CMAJ 1998;158:75.", "strep sore throat pharyngitis tonsillitis")


def _lights(v):
    criteria = []
    if v["pp"] / v["sp"] > 0.5:
        criteria.append("pleural / serum protein above 0.5")
    if v["pl"] / v["sl"] > 0.6:
        criteria.append("pleural / serum LDH above 0.6")
    if v.get("uln") is not None and v["pl"] > (2 / 3) * v["uln"]:
        criteria.append("pleural LDH above two thirds of the upper normal serum LDH")
    results = [("Protein ratio", _f(v["pp"] / v["sp"], 2), ""), ("LDH ratio", _f(v["pl"] / v["sl"], 2), "")]
    if criteria:
        return _out(results, "Exudate: " + "; ".join(criteria), "warn",
                    ["Diuretic-treated heart failure can be misclassified as an exudate."])
    return _out(results, "Transudate: no criterion met", "ok")


register("lights", "Light's criteria", "Lungs & critical care", "Pleural effusion: exudate or transudate.",
         [num("pp", "Pleural fluid protein", 0.1, 10, units=[("g/dL", 1), ("g/L", 0.1)]),
          num("sp", "Serum protein", 1, 15, units=[("g/dL", 1), ("g/L", 0.1)]),
          num("pl", "Pleural fluid LDH", 1, 50000, "U/L"), num("sl", "Serum LDH", 10, 20000, "U/L"),
          num("uln", "Upper normal limit of serum LDH", 50, 1000, "U/L", optional=True, hint="Optional: your laboratory's limit")],
         _lights, "Light RW et al. Ann Intern Med 1972;77:507.", "pleural effusion exudate transudate")


# ===========================================================================
# Emergency
# ===========================================================================

def _gcs(v):
    total = v["e"] + v["v"] + v["m"]
    if total >= 13:
        text, tone = "Mild brain injury (13-15)", "ok"
    elif total >= 9:
        text, tone = "Moderate brain injury (9-12)", "warn"
    else:
        text, tone = "Severe brain injury (8 or less): airway protection is usually needed", "bad"
    return _out([("GCS", f"{total}", f"E{v['e']} V{v['v']} M{v['m']}")], text, tone)


register("gcs", "Glasgow Coma Scale", "Emergency", "Level of consciousness.",
         [choice("e", "Eye opening", [("Spontaneous", 4), ("To sound", 3), ("To pressure / pain", 2), ("None", 1)]),
          choice("v", "Verbal response", [("Oriented", 5), ("Confused", 4), ("Words", 3), ("Sounds", 2), ("None", 1)]),
          choice("m", "Motor response", [("Obeys commands", 6), ("Localizing", 5), ("Normal flexion (withdraws)", 4),
                                         ("Abnormal flexion", 3), ("Extension", 2), ("None", 1)])],
         _gcs, "Teasdale G, Jennett B. Lancet 1974;2:81.", "coma consciousness head injury")


def _parkland(v):
    total = 4 * v["weight"] * v["tbsa"]
    return _out([("Total in the first 24 hours", _f(total, 0), "mL"),
                 ("First 8 hours (from the time of the burn)", _f(total / 2, 0), f"mL = {_f(total / 16, 0)} mL/hour"),
                 ("Next 16 hours", _f(total / 2, 0), f"mL = {_f(total / 32, 0)} mL/hour")], "", "info",
                ["Ringer's lactate. Count second and third degree burns only.",
                 "A starting point: adjust to urine output (adults 0.5 mL/kg/hour, children 1 mL/kg/hour).",
                 "Children also need maintenance fluid."])


register("parkland", "Parkland formula (burns)", "Emergency", "Fluid resuscitation in the first 24 hours.",
         [num("weight", "Weight", 1, 300, units=U_WEIGHT), num("tbsa", "Burned body surface area", 1, 100, "% TBSA")],
         _parkland, "Baxter CR, Shires T. Ann N Y Acad Sci 1968;150:874.", "burn fluid resuscitation")


def _drip(v):
    ml_hr = v["volume"] / v["hours"]
    results = [("Pump rate", _f(ml_hr, 1), "mL/hour")]
    results.append(("Gravity set", _f(ml_hr * v["factor"] / 60, 0), "drops/min"))
    return _out(results, "", "info")


register("drip_rate", "IV infusion rate", "Emergency", "mL/hour and drops/min for a volume over a time.",
         [num("volume", "Volume", 1, 10000, "mL"), num("hours", "Over", 0.05, 100, "hours"),
          choice("factor", "Giving set", [("10 drops/mL", 10), ("15 drops/mL", 15), ("20 drops/mL (standard)", 20),
                                          ("60 drops/mL (micro)", 60)], default=2)],
         _drip, "Arithmetic: volume / time; x drop factor / 60.", "infusion drops drip")

score("alvarado", "Alvarado score", "Emergency", "Likelihood of acute appendicitis.",
      [check("migr", "Pain migrating to the right lower quadrant"), check("anorexia", "Anorexia"),
       check("nausea", "Nausea or vomiting"), check("tender", "Right lower quadrant tenderness", 2),
       check("rebound", "Rebound tenderness"), check("fever", "Temperature 37.3 °C or more"),
       check("wbc", "White cells above 10,000 /µL", 2), check("shift", "Neutrophil left shift (above 75%)")],
      [(4, "Appendicitis unlikely", "ok"), (6, "Possible appendicitis: observe or image", "warn"),
       (8, "Probable appendicitis: surgical review", "bad"), (10, "Very probable appendicitis", "bad")],
      "Alvarado A. Ann Emerg Med 1986;15:557.", "appendicitis abdominal pain")


# ===========================================================================
# Liver & GI
# ===========================================================================

def _meld(v):
    dial = v["dialysis"]
    results = [("MELD 3.0", str(int(cc.calculate_meld3(v["sex"], v["bili"], v["inr"], v["cr"], v["na"], v["alb"], dial))), "points"),
               ("MELD-Na", str(int(cc.calculate_meld_na(v["bili"], v["inr"], v["cr"], v["na"], dial))), "points"),
               ("MELD (original)", str(int(cc.calculate_meld(v["bili"], v["inr"], v["cr"], dial))), "points")]
    m = cc.calculate_meld_na(v["bili"], v["inr"], v["cr"], v["na"], dial)
    text, tone = _band(m, [(9, "3-month mortality about 2%", "ok"), (19, "3-month mortality about 6%", "warn"),
                           (29, "3-month mortality about 20%", "bad"), (39, "3-month mortality about 50%", "bad"),
                           (40, "3-month mortality above 70%", "bad")])
    return _out(results, text + " (by MELD-Na)", tone, ["For patients aged 12 or older. Transplant programs now use MELD 3.0."])


register("meld", "MELD score", "Liver & GI", "End-stage liver disease: MELD 3.0, MELD-Na and original.",
         [SEX, num("bili", "Bilirubin", 0.1, 60, units=U_BILI), num("inr", "INR", 0.5, 15),
          num("cr", "Creatinine", 0.1, 25, units=U_CREAT), num("na", "Sodium", 100, 180, "mmol/L"),
          num("alb", "Albumin", 0.5, 6, units=U_ALBUMIN),
          check("dialysis", "Dialysis at least twice in the past week", 0)],
         _meld, "Kim WR et al. Gastroenterology 2021;161:1887. Kamath PS et al. Hepatology 2001;33:464.", "cirrhosis transplant liver")


def _child(v):
    b = v["bili"]
    a = v["alb"]
    i = v["inr"]
    s = (1 if b < 2 else 2 if b <= 3 else 3) + (1 if a > 3.5 else 2 if a >= 2.8 else 3) + (1 if i < 1.7 else 2 if i <= 2.3 else 3)
    s += v["ascites"] + v["enc"]
    if s <= 6:
        text, tone = "Class A (5-6): well compensated; 1-year survival about 100%", "ok"
    elif s <= 9:
        text, tone = "Class B (7-9): significant functional compromise; 1-year survival about 80%", "warn"
    else:
        text, tone = "Class C (10-15): decompensated; 1-year survival about 45%", "bad"
    return _out([("Child-Pugh", str(s), "points")], text, tone,
                ["Many drug labels give hepatic dose adjustments by Child-Pugh class."])


register("child_pugh", "Child-Pugh score", "Liver & GI", "Severity of cirrhosis; used for hepatic drug dosing.",
         [num("bili", "Bilirubin", 0.1, 60, units=U_BILI), num("alb", "Albumin", 0.5, 6, units=U_ALBUMIN), num("inr", "INR", 0.5, 15),
          choice("ascites", "Ascites", [("None", 1), ("Slight (or controlled by diuretics)", 2), ("Moderate to severe", 3)]),
          choice("enc", "Encephalopathy", [("None", 1), ("Grade 1-2", 2), ("Grade 3-4", 3)])],
         _child, "Pugh RN et al. Br J Surg 1973;60:646.", "cirrhosis liver hepatic dosing")


def _fib4(v):
    fib = (v["age"] * v["ast"]) / (v["plt"] * math.sqrt(v["alt"]))
    if fib < 1.3:
        text, tone = "Below 1.3: advanced fibrosis unlikely", "ok"
    elif fib <= 2.67:
        text, tone = "1.3-2.67: indeterminate; a second test (e.g. elastography) is advised", "warn"
    else:
        text, tone = "Above 2.67: advanced fibrosis likely; refer to hepatology", "bad"
    return _out([("FIB-4", _f(fib, 2), "")], text, tone,
                ["Cut-offs for fatty liver disease. Use 2.0 instead of 1.3 above age 65; unreliable under 35."])


register("fib4", "FIB-4 index", "Liver & GI", "Non-invasive estimate of liver fibrosis.",
         [num("age", "Age", 18, 120, "years"), num("ast", "AST", 1, 10000, "U/L"), num("alt", "ALT", 1, 10000, "U/L"),
          num("plt", "Platelets", 1, 1500, "x10⁹/L")],
         _fib4, "Sterling RK et al. Hepatology 2006;43:1317. Shah AG et al. Clin Gastroenterol Hepatol 2009;7:1104.", "fibrosis nafld masld liver")


def _gbs(v):
    bun = v["bun"]
    s = 0 if bun < 18.2 else 2 if bun < 22.4 else 3 if bun < 28 else 4 if bun < 70 else 6
    hb = v["hb"]
    if v["sex"] == "M":
        s += 0 if hb >= 13 else 1 if hb >= 12 else 3 if hb >= 10 else 6
    else:
        s += 0 if hb >= 12 else 1 if hb >= 10 else 6
    sbp = v["sbp"]
    s += 0 if sbp >= 110 else 1 if sbp >= 100 else 2 if sbp >= 90 else 3
    s += (1 if v["hr"] >= 100 else 0) + (1 if v["melena"] else 0) + (2 if v["syncope"] else 0)
    s += (2 if v["liver"] else 0) + (2 if v["hf"] else 0)
    if s <= 1:
        text, tone = "Very low risk (0-1): outpatient management can be considered", "ok"
    elif s <= 5:
        text, tone = "Needs hospital assessment and endoscopy", "warn"
    else:
        text, tone = "Above 5: high likelihood of needing intervention (transfusion, endoscopic therapy, surgery)", "bad"
    return _out([("Glasgow-Blatchford score", str(s), "points")], text, tone)


register("blatchford", "Glasgow-Blatchford score", "Liver & GI", "Upper GI bleeding: need for intervention.",
         [SEX, num("bun", "Urea nitrogen", 1, 300, units=U_BUN), num("hb", "Hemoglobin", 2, 25, units=U_HB),
          num("sbp", "Systolic blood pressure", 30, 300, "mmHg"), num("hr", "Heart rate", 20, 250, "/min"),
          check("melena", "Melena"), check("syncope", "Syncope", 2), check("liver", "Liver disease", 2),
          check("hf", "Heart failure", 2)],
         _gbs, "Blatchford O et al. Lancet 2000;356:1318.", "gi bleed hematemesis melena")

score("bisap", "BISAP score", "Liver & GI", "Severity of acute pancreatitis in the first 24 hours.",
      [check("bun", "BUN above 25 mg/dL (urea above 8.9 mmol/L)"), check("ms", "Impaired mental status"),
       check("sirs", "SIRS: 2 or more criteria"), check("age", "Age above 60"), check("eff", "Pleural effusion on imaging")],
      [(2, "Lower risk (mortality below 2%)", "ok"), (5, "3 or more: higher risk of organ failure and death (mortality above 15% at 5)", "bad")],
      "Wu BU et al. Gut 2008;57:1698.", "pancreatitis severity")


# ===========================================================================
# Neurology
# ===========================================================================

score("abcd2", "ABCD² score", "Neurology", "Early stroke risk after a TIA.",
      [check("age", "Age 60 or older"), check("bp", "Blood pressure 140/90 mmHg or higher at first assessment"),
       choice("clin", "Clinical features", [("Unilateral weakness", 2), ("Speech disturbance without weakness", 1), ("Other", 0)]),
       choice("dur", "Duration of symptoms", [("60 minutes or more", 2), ("10-59 minutes", 1), ("Under 10 minutes", 0)]),
       check("dm", "Diabetes")],
      [(3, "Low risk (2-day stroke risk about 1%)", "ok"), (5, "Moderate risk (about 4%)", "warn"), (7, "High risk (about 8%)", "bad")],
      "Johnston SC et al. Lancet 2007;369:283.", "tia stroke",
      ["Current guidelines advise urgent assessment of every TIA, whatever the score."])

_NIHSS_ARM = [("No drift", 0), ("Drift before 10 seconds", 1), ("Some effort against gravity", 2),
              ("No effort against gravity", 3), ("No movement", 4)]
_NIHSS_LEG = [("No drift", 0), ("Drift before 5 seconds", 1), ("Some effort against gravity", 2),
              ("No effort against gravity", 3), ("No movement", 4)]
score("nihss", "NIH Stroke Scale", "Neurology", "Severity of acute stroke.",
      [choice("1a", "1a. Level of consciousness", [("Alert", 0), ("Arousable by minor stimulation", 1),
                                                   ("Needs repeated or painful stimulation", 2), ("Reflex responses only / unresponsive", 3)]),
       choice("1b", "1b. Questions (month, age)", [("Both correct", 0), ("One correct", 1), ("Neither correct", 2)]),
       choice("1c", "1c. Commands (open-close eyes, grip)", [("Both performed", 0), ("One performed", 1), ("Neither", 2)]),
       choice("2", "2. Best gaze", [("Normal", 0), ("Partial gaze palsy", 1), ("Forced deviation / total gaze paresis", 2)]),
       choice("3", "3. Visual fields", [("No visual loss", 0), ("Partial hemianopia", 1), ("Complete hemianopia", 2), ("Bilateral hemianopia", 3)]),
       choice("4", "4. Facial palsy", [("Normal", 0), ("Minor", 1), ("Partial (lower face)", 2), ("Complete", 3)]),
       choice("5a", "5a. Left arm", _NIHSS_ARM), choice("5b", "5b. Right arm", _NIHSS_ARM),
       choice("6a", "6a. Left leg", _NIHSS_LEG), choice("6b", "6b. Right leg", _NIHSS_LEG),
       choice("7", "7. Limb ataxia", [("Absent", 0), ("In one limb", 1), ("In two limbs", 2)]),
       choice("8", "8. Sensory", [("Normal", 0), ("Mild to moderate loss", 1), ("Severe or total loss", 2)]),
       choice("9", "9. Best language", [("No aphasia", 0), ("Mild to moderate aphasia", 1), ("Severe aphasia", 2), ("Mute / global aphasia", 3)]),
       choice("10", "10. Dysarthria", [("Normal", 0), ("Mild to moderate", 1), ("Severe / anarthria", 2)]),
       choice("11", "11. Extinction and inattention", [("None", 0), ("In one modality", 1), ("Profound / more than one modality", 2)])],
      [(0, "No stroke symptoms", "ok"), (4, "Minor stroke (1-4)", "ok"), (15, "Moderate stroke (5-15)", "warn"),
       (20, "Moderate to severe stroke (16-20)", "bad"), (42, "Severe stroke (21-42)", "bad")],
      "Brott T et al. Stroke 1989;20:864. NINDS NIH Stroke Scale.", "stroke thrombolysis")


# ===========================================================================
# Pediatrics
# ===========================================================================

def _peds_dose(v):
    per_day = v["dose"] * v["weight"] if v["basis"] == "day" else v["dose"] * v["weight"] * v["freq"]
    per_dose = per_day / v["freq"]
    notes = []
    capped = False
    if v.get("max_dose") is not None and per_dose > v["max_dose"]:
        per_dose, capped = v["max_dose"], True
        per_day = per_dose * v["freq"]
        notes.append("The weight-based dose is above the maximum single dose you entered, so the maximum is shown.")
    results = [("Each dose", _f(per_dose, 2), "mg"), ("Per day", _f(per_day, 2), f"mg in {int(v['freq'])} dose(s)")]
    if v.get("conc") is not None:
        results.append(("Volume per dose", _f(per_dose / v["conc"], 2), "mL"))
    notes.append("Check the dose, the maximum and the interval against the drug's own reference before prescribing.")
    return _out(results, "Capped at the maximum single dose" if capped else "", "warn" if capped else "info", notes)


register("peds_dose", "Dose by weight", "Pediatrics", "mg/kg dosing, with the volume for a liquid.",
         [num("weight", "Weight", 0.4, 200, units=U_WEIGHT), num("dose", "Dose", 0.0001, 1000, "mg/kg"),
          choice("basis", "The dose is", [("per dose", "dose"), ("per day (to be divided)", "day")], default=0),
          choice("freq", "Doses per day", [("1", 1), ("2", 2), ("3", 3), ("4", 4), ("6", 6)], default=0),
          num("max_dose", "Maximum single dose", 0.001, 100000, "mg", optional=True, hint="Optional"),
          num("conc", "Liquid strength", 0.001, 10000, "mg/mL", optional=True, hint="Optional: e.g. 250 mg/5 mL = 50 mg/mL")],
         _peds_dose, "Arithmetic: dose x weight.", "pediatric dosing mg/kg children syrup")


def _peds_est(v):
    age = v["age"]
    if age < 1:
        w = 0.5 * (age * 12) + 4
    elif age <= 5:
        w = 2 * age + 8
    else:
        w = 3 * age + 7
    results = [("Estimated weight", _f(w, 1), "kg")]
    if age >= 1:
        results += [("Tracheal tube, cuffed", _f(age / 4 + 3.5, 1), "mm internal diameter"),
                    ("Tracheal tube, uncuffed", _f(age / 4 + 4, 1), "mm internal diameter"),
                    ("Tube depth at the lips", _f(age / 2 + 12, 1), "cm")]
    results += [("Fluid bolus (10 mL/kg)", _f(10 * w, 0), "mL"), ("Defibrillation (4 J/kg)", _f(4 * w, 0), "J"),
                ("Adrenaline 1:10,000 in arrest (0.1 mL/kg)", _f(0.1 * w, 1), "mL"),
                ("Glucose 10% (2 mL/kg)", _f(2 * w, 0), "mL")]
    return _out(results, "", "info", ["Estimates for emergencies when the child cannot be weighed: use the real weight when known."])


register("peds_emergency", "Pediatric emergency estimates", "Pediatrics", "Weight, tube size and resuscitation doses from age.",
         [num("age", "Age", 0, 12, "years", hint="Use decimals for infants: 6 months = 0.5")],
         _peds_est, "Advanced Paediatric Life Support (APLS) formulae; Resuscitation Council UK paediatric guidelines.",
         "apls weight ett tube resuscitation")

_APGAR_2 = lambda zero, one, two: [(zero, 0), (one, 1), (two, 2)]  # noqa: E731
score("apgar", "APGAR score", "Pediatrics", "Newborn condition at 1 and 5 minutes.",
      [choice("a", "Appearance (colour)", _APGAR_2("Blue or pale all over", "Body pink, limbs blue", "Pink all over")),
       choice("p", "Pulse", _APGAR_2("Absent", "Below 100/min", "100/min or more")),
       choice("g", "Grimace (reflex irritability)", _APGAR_2("No response", "Grimace", "Cry, cough or sneeze")),
       choice("t", "Activity (muscle tone)", _APGAR_2("Limp", "Some flexion", "Active movement")),
       choice("r", "Respiration", _APGAR_2("Absent", "Slow or irregular", "Good, crying"))],
      [(3, "Low (0-3)", "bad"), (6, "Moderately abnormal (4-6)", "warn"), (10, "Reassuring (7-10)", "ok")],
      "Apgar V. Curr Res Anesth Analg 1953;32:260.", "newborn neonate delivery",
      ["Resuscitation is never delayed to assign the score."])


# ===========================================================================
# Obstetrics
# ===========================================================================

def _edd(v):
    lmp = v["lmp"]
    today = datetime.date.today()
    cycle = round(v.get("cycle") or 28)   # whole days: a typed 28 arrives as 28.0
    edd = lmp + datetime.timedelta(days=280 + (cycle - 28))
    days = (today - lmp).days - (cycle - 28)
    if days < 0 or days > 310:
        raise CalcError("The date gives a pregnancy outside 0-44 weeks: please check it.")
    weeks, rest = divmod(days, 7)
    trimester = "First trimester" if weeks < 14 else "Second trimester" if weeks < 28 else "Third trimester"
    return _out([("Estimated due date", edd.strftime("%d %b %Y"), ""), ("Gestational age today", f"{weeks} weeks {rest} days", ""),
                 ("Conception about", (lmp + datetime.timedelta(days=14 + (cycle - 28))).strftime("%d %b %Y"), "")],
                trimester, "info", ["A first-trimester ultrasound is more accurate than dates when they differ."])


register("due_date", "Pregnancy due date", "Obstetrics", "Due date and gestational age from the last period.",
         [date("lmp", "First day of the last menstrual period"),
          num("cycle", "Cycle length", 21, 45, "days", optional=True, default=28, hint="Optional: 28 if left as it is")],
         _edd, "Naegele's rule: last menstrual period + 280 days, adjusted for cycle length.", "edd pregnancy gestational age lmp")

score("bishop", "Bishop score", "Obstetrics", "Cervical readiness for induction of labour.",
      [choice("dil", "Dilation", [("Closed", 0), ("1-2 cm", 1), ("3-4 cm", 2), ("5 cm or more", 3)]),
       choice("eff", "Effacement", [("0-30%", 0), ("40-50%", 1), ("60-70%", 2), ("80% or more", 3)]),
       choice("station", "Station", [("-3", 0), ("-2", 1), ("-1 or 0", 2), ("+1 or +2", 3)]),
       choice("cons", "Consistency", [("Firm", 0), ("Medium", 1), ("Soft", 2)]),
       choice("pos", "Position", [("Posterior", 0), ("Mid", 1), ("Anterior", 2)])],
      [(5, "Unfavourable cervix (5 or less): cervical ripening is usually needed", "warn"),
       (7, "Intermediate (6-7)", "info"), (13, "Favourable cervix (8 or more): induction is likely to succeed", "ok")],
      "Bishop EH. Obstet Gynecol 1964;24:266.", "induction labour cervix")


# ===========================================================================
# Hematology
# ===========================================================================

def _anc(v):
    anc = v["wbc"] * 1000 * (v["neut"] + (v.get("bands") or 0)) / 100
    if anc >= 1500:
        text, tone = "No neutropenia (1,500 /µL or more)", "ok"
    elif anc >= 1000:
        text, tone = "Mild neutropenia (1,000-1,500 /µL)", "warn"
    elif anc >= 500:
        text, tone = "Moderate neutropenia (500-1,000 /µL)", "warn"
    else:
        text, tone = "Severe neutropenia (below 500 /µL): high infection risk", "bad"
    return _out([("Absolute neutrophil count", f"{anc:,.0f}", "/µL"), ("", _f(anc / 1000, 2), "x10⁹/L")], text, tone)


register("anc", "Absolute neutrophil count", "Hematology", "ANC from the white cell count and differential.",
         [num("wbc", "White cell count", 0.01, 500, "x10⁹/L (= x10³/µL)"), num("neut", "Neutrophils (segmented)", 0, 100, "%"),
          num("bands", "Bands", 0, 100, "%", optional=True, hint="Optional")],
         _anc, "Standard formula: white cells x (neutrophils % + bands %).", "neutropenia febrile chemotherapy")

score("four_ts", "4Ts score (HIT)", "Hematology", "Pre-test probability of heparin-induced thrombocytopenia.",
      [choice("t1", "Thrombocytopenia", [("Fall above 50% and nadir 20 x10⁹/L or more", 2),
                                         ("Fall 30-50%, or nadir 10-19 x10⁹/L", 1), ("Fall below 30%, or nadir under 10 x10⁹/L", 0)]),
       choice("t2", "Timing of the platelet fall", [("Days 5-10, or within 1 day with heparin in the past 30 days", 2),
                                                    ("Consistent but unclear; after day 10; or within 1 day with heparin 30-100 days ago", 1),
                                                    ("Within 4 days without recent heparin", 0)]),
       choice("t3", "Thrombosis or other sequelae", [("New thrombosis, skin necrosis, or acute systemic reaction to heparin", 2),
                                                     ("Progressive or recurrent thrombosis, red skin lesions, or suspected thrombosis", 1),
                                                     ("None", 0)]),
       choice("t4", "Other causes of thrombocytopenia", [("None apparent", 2), ("Possible", 1), ("Definite", 0)])],
      [(3, "Low probability (below 1%): HIT is very unlikely", "ok"),
       (5, "Intermediate probability (about 10%): stop heparin, test for HIT antibodies", "warn"),
       (8, "High probability (about 50%): stop heparin, start a non-heparin anticoagulant, test", "bad")],
      "Lo GK et al. J Thromb Haemost 2006;4:759.", "hit heparin platelets thrombocytopenia")


# ===========================================================================
# Endocrine
# ===========================================================================

_STEROIDS = [("Hydrocortisone", 20.0), ("Cortisone", 25.0), ("Prednisone", 5.0), ("Prednisolone", 5.0),
             ("Methylprednisolone", 4.0), ("Triamcinolone", 4.0), ("Dexamethasone", 0.75), ("Betamethasone", 0.6)]


def _steroid(v):
    base = v["dose"] / v["drug"]
    results = [(name, _f(base * eq, 2), "mg") for name, eq in _STEROIDS]
    return _out(results, "Equivalent anti-inflammatory (glucocorticoid) doses", "info",
                ["Approximate, for oral or IV dosing. Mineralocorticoid effect and duration of action differ between drugs."])


register("steroid", "Steroid conversion", "Endocrine", "Equivalent glucocorticoid doses.",
         [choice("drug", "From", _STEROIDS), num("dose", "Dose", 0.01, 5000, "mg")],
         _steroid, "Standard equivalence table (e.g. Liu D et al. Allergy Asthma Clin Immunol 2013;9:30).",
         "corticosteroid prednisone dexamethasone hydrocortisone equivalent")


def _homa(v):
    homa = v["glu"] * v["ins"] / 405
    text, tone = ("Above 2.5: suggests insulin resistance (cut-offs vary by population)", "warn") if homa > 2.5 else \
                 ("2.5 or below", "ok")
    return _out([("HOMA-IR", _f(homa, 2), "")], text, tone, ["Fasting sample. Not valid on insulin treatment."])


register("homa_ir", "HOMA-IR", "Endocrine", "Insulin resistance from fasting glucose and insulin.",
         [num("glu", "Fasting glucose", 30, 600, units=U_GLUCOSE), num("ins", "Fasting insulin", 0.5, 500, "µU/mL")],
         _homa, "Matthews DR et al. Diabetologia 1985;28:412.", "insulin resistance diabetes")


# ===========================================================================
# Psychiatry
# ===========================================================================

_FREQ4 = [("Not at all", 0), ("Several days", 1), ("More than half the days", 2), ("Nearly every day", 3)]


def _phq9(v):
    keys = [f"q{i}" for i in range(1, 10)]
    total = sum(v[k] for k in keys)
    text, tone = _band(total, [(4, "Minimal depression (0-4)", "ok"), (9, "Mild depression (5-9)", "ok"),
                               (14, "Moderate depression (10-14)", "warn"), (19, "Moderately severe depression (15-19)", "bad"),
                               (27, "Severe depression (20-27)", "bad")])
    notes = ["A screening and monitoring tool: the diagnosis needs a clinical interview."]
    if v["q9"] > 0:
        tone = "bad"
        notes.insert(0, "Question 9 is positive: assess suicide risk now.")
    return _out([("PHQ-9", str(total), "points")], text, tone, notes)


register("phq9", "PHQ-9", "Psychiatry", "Depression screening and severity. Over the last 2 weeks:",
         [choice("q1", "Little interest or pleasure in doing things", _FREQ4),
          choice("q2", "Feeling down, depressed or hopeless", _FREQ4),
          choice("q3", "Trouble falling or staying asleep, or sleeping too much", _FREQ4),
          choice("q4", "Feeling tired or having little energy", _FREQ4),
          choice("q5", "Poor appetite or overeating", _FREQ4),
          choice("q6", "Feeling bad about yourself, or that you are a failure or have let yourself or your family down", _FREQ4),
          choice("q7", "Trouble concentrating on things, such as reading or watching television", _FREQ4),
          choice("q8", "Moving or speaking noticeably slowly, or being fidgety or restless", _FREQ4),
          choice("q9", "Thoughts that you would be better off dead, or of hurting yourself", _FREQ4)],
         _phq9, "Kroenke K, Spitzer RL, Williams JBW. J Gen Intern Med 2001;16:606.", "depression screening mood")

score("gad7", "GAD-7", "Psychiatry", "Anxiety screening and severity. Over the last 2 weeks:",
      [choice("q1", "Feeling nervous, anxious or on edge", _FREQ4),
       choice("q2", "Not being able to stop or control worrying", _FREQ4),
       choice("q3", "Worrying too much about different things", _FREQ4),
       choice("q4", "Trouble relaxing", _FREQ4),
       choice("q5", "Being so restless that it is hard to sit still", _FREQ4),
       choice("q6", "Becoming easily annoyed or irritable", _FREQ4),
       choice("q7", "Feeling afraid, as if something awful might happen", _FREQ4)],
      [(4, "Minimal anxiety (0-4)", "ok"), (9, "Mild anxiety (5-9)", "ok"), (14, "Moderate anxiety (10-14)", "warn"),
       (21, "Severe anxiety (15-21)", "bad")],
      "Spitzer RL et al. Arch Intern Med 2006;166:1092.", "anxiety screening",
      ["A score of 10 or more is the usual cut-off for further assessment."])


def _auditc(v):
    total = v["q1"] + v["q2"] + v["q3"]
    cut = 3 if v["sex"] == "F" else 4
    if total >= cut:
        text, tone = f"Positive ({cut} or more): hazardous drinking or alcohol use disorder is likely", "warn"
    else:
        text, tone = f"Negative (below {cut})", "ok"
    return _out([("AUDIT-C", str(total), "points")], text, tone)


register("auditc", "AUDIT-C", "Psychiatry", "Screening for hazardous alcohol use.",
         [SEX,
          choice("q1", "How often do you have a drink containing alcohol?",
                 [("Never", 0), ("Monthly or less", 1), ("2-4 times a month", 2), ("2-3 times a week", 3), ("4 or more times a week", 4)]),
          choice("q2", "How many drinks on a typical drinking day?",
                 [("1-2", 0), ("3-4", 1), ("5-6", 2), ("7-9", 3), ("10 or more", 4)]),
          choice("q3", "How often 6 or more drinks on one occasion?",
                 [("Never", 0), ("Less than monthly", 1), ("Monthly", 2), ("Weekly", 3), ("Daily or almost daily", 4)])],
         _auditc, "Bush K et al. Arch Intern Med 1998;158:1789.", "alcohol screening")

score("cage", "CAGE questionnaire", "Psychiatry", "Brief screen for alcohol problems.",
      [check("c", "Have you ever felt you should Cut down on your drinking?"),
       check("a", "Have people Annoyed you by criticizing your drinking?"),
       check("g", "Have you ever felt bad or Guilty about your drinking?"),
       check("e", "Have you ever had a drink first thing in the morning (Eye-opener)?")],
      [(1, "Below the cut-off", "ok"), (4, "2 or more: clinically significant; assess for alcohol use disorder", "warn")],
      "Ewing JA. JAMA 1984;252:1905.", "alcohol screening")


# ===========================================================================
# Body & dosing
# ===========================================================================

def _ibw(sex: str, height_cm: float) -> float:
    inches_over = max(0.0, height_cm / 2.54 - 60)
    return (50.0 if sex == "M" else 45.5) + 2.3 * inches_over


def _bmi(v):
    bmi = cc.calculate_bmi(v["weight"], v["height"])
    tone = "ok" if 18.5 <= bmi < 25 else "warn" if bmi < 30 else "bad"
    return _out([("BMI", _f(bmi, 1), "kg/m²"),
                 ("Body surface area (Mosteller)", _f(cc.calculate_bsa_mosteller(v["weight"], v["height"]), 2), "m²"),
                 ("Body surface area (Du Bois)", _f(cc.calculate_bsa_dubois(v["weight"], v["height"]), 2), "m²")],
                cc.bmi_category(bmi).capitalize(), tone, ["BMI categories are for adults (WHO)."])


register("bmi", "BMI & body surface area", "Body & dosing", "Body mass index and BSA for dosing.",
         [num("weight", "Weight", 1, 400, units=U_WEIGHT), num("height", "Height", 30, 250, units=U_HEIGHT)],
         _bmi, "WHO BMI classification. Mosteller RD. N Engl J Med 1987;317:1098.", "bsa obesity chemotherapy")


def _ibw_calc(v):
    ibw = _ibw(v["sex"], v["height"])
    results = [("Ideal body weight", _f(ibw, 1), "kg")]
    notes = ["Devine formula; meant for adults 152 cm (5 ft) or taller."]
    if v.get("weight") is not None:
        results.append(("Adjusted body weight", _f(ibw + 0.4 * (v["weight"] - ibw), 1), "kg"))
        results.append(("Actual weight is", _f(v["weight"] / ibw * 100, 0), "% of ideal"))
        notes.append("Adjusted weight (ideal + 0.4 x the excess) is used for some drugs in obesity, e.g. aminoglycosides.")
    return _out(results, "", "info", notes)


register("ibw", "Ideal & adjusted body weight", "Body & dosing", "Devine formula, for drug dosing and tidal volume.",
         [SEX, num("height", "Height", 120, 250, units=U_HEIGHT),
          num("weight", "Actual weight", 20, 400, units=U_WEIGHT, optional=True, hint="Optional: gives the adjusted weight")],
         _ibw_calc, "Devine BJ. Drug Intell Clin Pharm 1974;8:650.", "ibw devine dosing weight")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def _public_input(i: dict) -> dict:
    out = {"key": i["key"], "label": i["label"], "type": i["type"]}
    if i.get("hint"):
        out["hint"] = i["hint"]
    if i["type"] == "num":
        out["optional"] = bool(i.get("optional"))
        if i.get("default") is not None:
            out["default"] = i["default"]
        out["units"] = [u[0] for u in i["units"]] if i.get("units") else ([i["unit"]] if i.get("unit") else [])
    elif i["type"] == "choice":
        out["options"] = [o[0] for o in i["options"]]
        if i.get("default") is not None:
            out["default"] = i["default"]
    elif i["type"] == "check":
        out["points"] = i["points"]
    return out


def catalog() -> list[dict]:
    """Everything the mini app needs to list the calculators and draw their forms."""
    return [
        {
            "id": c["id"], "name": c["name"], "category": c["category"], "about": c["about"], "ref": c["ref"],
            "keywords": c["keywords"], "inputs": [_public_input(i) for i in c["inputs"]],
        }
        for c in CALCS.values()
    ]


def _number(i: dict, raw, unit_index) -> float | None:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        if i.get("optional"):
            return None
        raise CalcError(f"{i['label']} is needed.")
    if isinstance(raw, bool):
        raise CalcError(f"{i['label']} must be a number.")
    try:
        value = float(str(raw).replace(",", ".")) if isinstance(raw, str) else float(raw)
    except (TypeError, ValueError):
        raise CalcError(f"{i['label']} must be a number.")
    if not math.isfinite(value):
        raise CalcError(f"{i['label']} must be a number.")
    label, factor = (i["units"][0] if i.get("units") else (i.get("unit") or "", 1))
    if i.get("units"):
        try:
            label, factor = i["units"][int(unit_index or 0)]
        except (ValueError, IndexError, TypeError):
            raise CalcError(f"Unknown unit for {i['label']}.")
    base = value * factor
    lo, hi = i["min"], i["max"]
    if not (lo - 1e-9 <= base <= hi + 1e-9):
        raise CalcError(
            f"{i['label']} of {_f(value, 4)} {label} is outside the plausible range "
            f"({_f(lo / factor, 2)}-{_f(hi / factor, 2)} {label}). Check the value and its unit."
        )
    return base


def compute(calc_id: str, raw: dict) -> dict:
    """
    raw: {key: value} as typed, plus {key + "__unit": index} for a number
    given in one of its alternative units. Raises CalcError (message for
    the user) or KeyError (no such calculator).
    """
    calc = CALCS[calc_id]
    if not isinstance(raw, dict):
        raise CalcError("Nothing to calculate.")
    values = {}
    for i in calc["inputs"]:
        key, given = i["key"], raw.get(i["key"])
        if i["type"] == "num":
            values[key] = _number(i, given, raw.get(key + "__unit"))
        elif i["type"] == "check":
            values[key] = given is True
        elif i["type"] == "choice":
            if given is None or given == "":
                if i.get("default") is None:
                    raise CalcError(f"Choose an option for: {i['label']}")
                given = i["default"]
            if isinstance(given, bool) or not isinstance(given, int) or not (0 <= given < len(i["options"])):
                raise CalcError(f"Choose an option for: {i['label']}")
            values[key] = i["options"][given][1]
        elif i["type"] == "date":
            try:
                values[key] = datetime.date.fromisoformat(str(given))
            except (TypeError, ValueError):
                raise CalcError(f"{i['label']}: pick a date.")
    try:
        out = calc["fn"](values)
    except (cc.CalcInputError, renal_calc.RenalInputError) as e:
        raise CalcError(str(e))
    except (ZeroDivisionError, OverflowError, ValueError) as e:
        if isinstance(e, CalcError):
            raise
        raise CalcError("These values can't be calculated: please check them.")
    out["ref"] = calc["ref"]
    return out
