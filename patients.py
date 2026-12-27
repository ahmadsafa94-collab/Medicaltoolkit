"""
Patient medication lists (Drugs > Patients).

A customer keeps a short record per patient -- complaints, diagnoses, drugs
with doses, and the few facts dosing depends on (age, sex, weight,
creatinine, liver status, pregnancy, allergies) -- and the list is checked
every time it changes.

Two levels of check:

  quick_alerts()   free, automatic, no AI. Fixed rules only:
                     - drug-drug interactions (the interaction checker's
                       own rule findings: interaction_rules / _classes)
                     - kidney and liver: the drug's own label sentences
                       about renal / hepatic impairment, shown when the
                       patient's kidney function or liver status calls
                       for them
                     - pregnancy, older adults (AGS Beers Criteria),
                       allergies, drug-disease rules
  ai_review()      on request, one "question" from the allowance. The
                   interaction checker's full AI pass, plus a dose review
                   of every drug against its label for THIS patient.

Every alert has a stable key, so one the customer dismissed (with a reason)
stays quiet for that patient -- unless its severity later rises.

Privacy: a patient is a label (initials or a nickname), never a full name
or ID number. Records are per user, in STORAGE_DIR/<user>/patients.json.
"""

import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time

import cost_ledger
import interaction_ai
import interaction_db
import interaction_classes
import interaction_rules
import renal_calc
from config import CLAUDE_MODEL
from model_choice import pick
from paths import user_dir
from pdf_processor import client

logger = logging.getLogger(__name__)

MAX_PATIENTS = 200   # for everyone: the automatic checks cost nothing (owner, 24 Dec 2026; 3 without a plan before)
MAX_DRUGS = 15           # the interaction checker's own limit
MAX_LIST_ITEMS = 12      # complaints, diagnoses, allergies
RANK = interaction_classes.RANK
DISMISS_REASONS = ["Aware: monitoring", "Benefit outweighs the risk", "Not relevant for this patient", "Already adjusted"]

_lock = threading.RLock()


class PatientError(Exception):
    """Shown to the user as it is."""


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

def _path(user_id: int) -> str:
    return os.path.join(user_dir(user_id), "patients.json")


def _load(user_id: int) -> dict:
    try:
        with open(_path(user_id), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(user_id: int, data: dict) -> None:
    path = _path(user_id)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def valid_id(pid) -> bool:
    return isinstance(pid, str) and re.fullmatch(r"[a-f0-9]{12}", pid) is not None


def _str(value, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _num(value, lo: float, hi: float, what: str):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise PatientError(f"{what} must be a number.")
    try:
        v = float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        raise PatientError(f"{what} must be a number.")
    if not (lo <= v <= hi):
        raise PatientError(f"{what} of {v:g} is outside the plausible range ({lo:g}-{hi:g}).")
    return v


def _list(value, limit: int = 80) -> list[str]:
    if isinstance(value, str):
        value = re.split(r"[,\n;]+", value)
    if not isinstance(value, list):
        return []
    out = []
    for item in value:
        s = _str(item, limit)
        if s and s.lower() not in (x.lower() for x in out):
            out.append(s)
    return out[:MAX_LIST_ITEMS]


def clean(body: dict, old: dict | None = None) -> dict:
    """A patient record from what the mini app sent (validated). Keeps the id, dismissals and review of `old`."""
    if not isinstance(body, dict):
        raise PatientError("Invalid patient.")
    label = _str(body.get("label"), 24)
    if not label:
        raise PatientError("Give the patient a label: initials or a nickname.")
    if re.search(r"\d{6,}", label):
        raise PatientError("Don't put ID or phone numbers in the label: use initials or a nickname.")
    sex = body.get("sex") if body.get("sex") in ("M", "F") else None
    cr_unit = body.get("cr_unit") if body.get("cr_unit") in ("mg/dL", "µmol/L") else "mg/dL"
    cr = _num(body.get("cr"), 0.1, 25, "Creatinine") if cr_unit == "mg/dL" else _num(body.get("cr"), 9, 2200, "Creatinine")
    drugs, seen = [], set()
    for d in body.get("drugs") or []:
        if not isinstance(d, dict):
            continue
        name = _str(d.get("name"), 80)
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        drugs.append({"name": name, "dose": _str(d.get("dose"), 80)})
    if len(drugs) > MAX_DRUGS:
        raise PatientError(f"A list can hold {MAX_DRUGS} drugs.")
    old = old or {}
    return {
        "id": old.get("id") or secrets.token_hex(6),
        "label": label,
        "age": _num(body.get("age"), 0, 120, "Age"),
        "sex": sex,
        "weight": _num(body.get("weight"), 0.4, 400, "Weight"),
        "cr": cr, "cr_unit": cr_unit,
        "liver": body.get("liver") if body.get("liver") in ("A", "B", "C") else None,
        "pregnant": bool(body.get("pregnant")) and sex == "F",
        "allergies": _list(body.get("allergies")),
        "complaints": _list(body.get("complaints"), 120),
        "diagnoses": _list(body.get("diagnoses"), 120),
        "drugs": drugs,
        "dismissed": old.get("dismissed") or {},
        "review": old.get("review"),
        "counts": old.get("counts") or {},
        "created_at": old.get("created_at") or int(time.time()),
        "updated_at": int(time.time()),
    }


def list_patients(user_id: int) -> list[dict]:
    out = sorted(_load(user_id).values(), key=lambda p: -p.get("updated_at", 0))
    return [
        {"id": p["id"], "label": p["label"], "age": p.get("age"), "sex": p.get("sex"), "drugs": len(p["drugs"]),
         "diagnoses": p.get("diagnoses") or [], "counts": p.get("counts") or {}, "updated_at": p.get("updated_at")}
        for p in out
    ]


def get(user_id: int, pid: str) -> dict | None:
    return _load(user_id).get(pid) if valid_id(pid) else None


def put(user_id: int, patient: dict, limit: int | None = None) -> dict:
    """Create or replace. limit: the most patients this user may have (checked on create only)."""
    with _lock:
        data = _load(user_id)
        if patient["id"] not in data and limit is not None and len(data) >= limit:
            raise PatientError(f"A list can hold {limit} patients. Delete one to add another.")
        data[patient["id"]] = patient
        _save(user_id, data)
    return patient


def delete(user_id: int, pid: str) -> None:
    with _lock:
        data = _load(user_id)
        if data.pop(pid, None) is not None:
            _save(user_id, data)


def update(user_id: int, pid: str, fn) -> dict | None:
    """Apply fn(patient) to the stored record under the lock; returns it."""
    with _lock:
        data = _load(user_id)
        p = data.get(pid)
        if p is None:
            return None
        fn(p)
        _save(user_id, data)
        return p


def public(p: dict) -> dict:
    out = {k: p.get(k) for k in ("id", "label", "age", "sex", "weight", "cr", "cr_unit", "liver", "pregnant",
                                 "allergies", "complaints", "diagnoses", "drugs", "updated_at")}
    out["reviewed_at"] = (p.get("review") or {}).get("at")
    return out


def signature(p: dict) -> str:
    """Changes whenever anything a review depends on changes."""
    basis = json.dumps([
        sorted((d["name"].lower(), d.get("dose") or "") for d in p["drugs"]), p.get("age"), p.get("sex"), p.get("weight"),
        p.get("cr"), p.get("cr_unit"), p.get("liver"), p.get("pregnant"), sorted(p.get("allergies") or []),
        sorted(p.get("diagnoses") or []), sorted(p.get("complaints") or []),
    ], ensure_ascii=False)
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Kidney function
# ---------------------------------------------------------------------------

# Names used outside the US for drugs the FDA labels under another name.
ALIASES = {
    "paracetamol": "acetaminophen", "salbutamol": "albuterol", "adrenaline": "epinephrine", "noradrenaline": "norepinephrine",
    "pethidine": "meperidine", "glibenclamide": "glyburide", "frusemide": "furosemide", "lignocaine": "lidocaine",
    "aciclovir": "acyclovir", "rifampicin": "rifampin", "ciclosporin": "cyclosporine", "thyroxine": "levothyroxine",
    "amoxycillin": "amoxicillin", "cefalexin": "cephalexin", "beclometasone": "beclomethasone", "torasemide": "torsemide",
    "glyceryl trinitrate": "nitroglycerin", "isoprenaline": "isoproterenol", "co-amoxiclav": "amoxicillin and clavulanate",
    "co-trimoxazole": "sulfamethoxazole and trimethoprim", "cotrimoxazole": "sulfamethoxazole and trimethoprim",
    "chlorphenamine": "chlorpheniramine", "dosulepin": "dothiepin", "bendrofluazide": "bendroflumethiazide",
    "colecalciferol": "cholecalciferol", "sodium valproate": "valproate", "phenobarbitone": "phenobarbital",
    "cefuroxime axetil": "cefuroxime", "metamizole": "dipyrone", "hyoscine": "scopolamine", "suxamethonium": "succinylcholine",
}


def kidney(p: dict) -> dict:
    """{"egfr", "crcl", "value", "basis"}: `value` is the number dosing is judged by (CrCl when weight is known)."""
    out = {"egfr": None, "crcl": None, "value": None, "basis": None}
    cr, age, sex = p.get("cr"), p.get("age"), p.get("sex")
    if cr is None or age is None or sex is None or age < 18:
        return out
    cr_mgdl = cr / 88.4 if p.get("cr_unit") == "µmol/L" else cr
    try:
        out["egfr"] = round(renal_calc.calculate_egfr_ckdepi_2021(age, sex, cr_mgdl))
        if p.get("weight"):
            out["crcl"] = round(renal_calc.calculate_crcl_cockcroft_gault(age, sex, p["weight"], cr_mgdl))
    except Exception:
        return out
    if out["crcl"] is not None:
        out["value"], out["basis"] = out["crcl"], f"CrCl {out['crcl']} mL/min (Cockcroft-Gault)"
    else:
        out["value"], out["basis"] = out["egfr"], f"eGFR {out['egfr']} mL/min/1.73 m² (CKD-EPI 2021)"
    return out


# ---------------------------------------------------------------------------
# Label text helpers
# ---------------------------------------------------------------------------

_RENAL_RE = re.compile(
    r"renal(ly)? (impair|insufficien|function|dysfunction|disease|dos)|kidney (disease|impairment|function)|"
    r"creatinine clearance|\bCrCl\b|\bCLcr\b|\beGFR\b|dialysis|mL/min", re.I)
_HEPATIC_RE = re.compile(
    r"hepatic(ally)? (impair|insufficien|dysfunction|disease)|liver (disease|impairment|dysfunction)|"
    r"Child-?Pugh|cirrhosis", re.I)
_PREG_HARM_RE = re.compile(
    r"contraindicated[^.]{0,80}pregnan|pregnan[^.]{0,120}contraindicated|fetal (harm|toxicity|death|injury)|"
    r"teratogen|birth defects?|should not be used (during|in) pregnan|avoid[^.]{0,60}pregnan|"
    r"discontinue[^.]{0,80}pregnan", re.I)
_FETAL_HARM_RE = re.compile(r"(can|may|could) cause fetal (harm|toxicity|death|injury)|causes? birth defects", re.I)
_PEDS_RE = re.compile(r"(safety|effectiveness)[^.]{0,80}pediatric[^.]{0,80}not been established|"
                      r"not (recommended|approved|indicated)[^.]{0,60}(pediatric|children)|contraindicated[^.]{0,60}(pediatric|children)", re.I)
_NO_ADJUST_RE = re.compile(r"no (dos\w+ )?adjustment|not necessary|not required|not needed|no clinically", re.I)
_CONTRA_RE = re.compile(r"contraindicat|do not (use|administer|give)|should not be (used|given)|must not", re.I)
_AVOID_RE = re.compile(r"\bavoid|not recommended", re.I)
_DOSE_FIELDS = ["Dosage & Administration", "Other Specific Populations", "Contraindications", "Warnings & Cautions", "Geriatric Use"]


def _bullets(sections: dict, fields: list[str]) -> list[tuple[str, str]]:
    out = []
    for field in fields:
        for b in (sections.get(field) or {}).get("bullets") or []:
            out.append((field, b))
    return out


_SENTENCE_RE = re.compile(r"(?<=[.;:])\s+(?=[A-Z(\[])")
_ACTION_RE = re.compile(
    r"reduc\w+|adjust\w*|lower (the )?(dos|start)|dos(e|age|ing) (should|must|reduction|adjustment|modification)|"
    r"caution|monitor|maximum|do not exceed|not to exceed|initiat\w+|start(ing)? (dos|at|with)|titrat\w+|"
    r"increase[sd]? (exposure|plasma|levels|the risk)|accumulat", re.I)


def _quote(sentence: str, match, limit: int = 340) -> str:
    """The sentence, cut around the match when it is long."""
    if len(sentence) <= limit:
        return sentence.strip()
    start = max(0, match.start() - limit // 3)
    cut = sentence[start:start + limit]
    if start > 0:
        cut = "… " + cut.split(" ", 1)[-1]
    return cut.rsplit(" ", 1)[0].strip() + " …"


_PEDS_WORD_RE = re.compile(r"pediatric|children|neonat|infant", re.I)


def _near(rx, sentence: str, m, reach: int = 130) -> bool:
    """rx within `reach` characters of the match: a long run-on sentence says many unrelated things."""
    return bool(rx.search(sentence[max(0, m.start() - reach):m.end() + reach]))


def _label_hit(sections: dict, fields: list[str], rx, need_action: bool = True, adult: bool = False):
    """
    The label sentence about `rx` (kidney, liver...) that most clearly tells the prescriber to do something:
    (field, quote, grade) with grade "contra", "avoid" or "action" -- or None. A sentence that only mentions
    the topic, or says no adjustment is needed, is not a hit when need_action is set.
    """
    best = None
    for field, text in _bullets(sections, fields):
        for sentence in _SENTENCE_RE.split(text):
            m = rx.search(sentence)
            if not m or len(sentence) < 25:
                continue
            if adult and _near(_PEDS_WORD_RE, sentence, m):
                continue  # advice for children
            if _near(_CONTRA_RE, sentence, m):
                score, grade = 4, "contra"
            elif _near(_AVOID_RE, sentence, m):
                score, grade = 3, "avoid"
            elif _near(_NO_ADJUST_RE, sentence, m):
                continue
            elif _near(_ACTION_RE, sentence, m):
                score, grade = 1 + (1 if re.search(r"\d", sentence) else 0), "action"
            elif need_action:
                continue
            else:
                score, grade = 0, "mention"
            if best is None or score > best[0]:
                best = (score, field, _quote(sentence, m), grade)
    return best[1:] if best else None


def _alert(kind, key, severity, drugs, title, detail="", action="", source="", quote=""):
    return {"key": key, "type": kind, "severity": severity, "drugs": list(drugs), "title": title, "detail": detail,
            "action": action, "source": source, "quote": quote}


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40]


def _pair_key(drugs: list[str]) -> str:
    return "ix|" + "+".join(sorted(d.lower() for d in drugs))


# ---------------------------------------------------------------------------
# Fixed rules: drug-disease, older adults, pregnancy, allergy
# ---------------------------------------------------------------------------

_NONSELECTIVE_BB = {"propranolol", "nadolol", "timolol", "sotalol", "carvedilol", "labetalol", "pindolol"}
_STEROIDS = {"prednisone", "prednisolone", "methylprednisolone", "dexamethasone", "hydrocortisone", "betamethasone",
             "triamcinolone", "budesonide", "cortisone"}
_D2_BLOCKERS = {"metoclopramide", "prochlorperazine", "promethazine"}
_PD_SAFE_ANTIPSYCHOTICS = {"quetiapine", "clozapine", "pimavanserin"}
_G6PD = {"primaquine", "dapsone", "rasburicase", "nitrofurantoin", "methylene blue", "pegloticase", "tafenoquine"}
_SEIZURE = {"tramadol", "bupropion", "clozapine", "meperidine", "pethidine"}
_TZD = {"pioglitazone", "rosiglitazone"}
_AMINOGLYCOSIDES = {"gentamicin", "tobramycin", "amikacin", "streptomycin", "neomycin"}
_PREG_AVOID = {"warfarin", "methotrexate", "valproate", "valproic acid", "divalproex", "isotretinoin", "acitretin",
               "thalidomide", "lenalidomide", "misoprostol", "ribavirin", "leflunomide", "mycophenolate", "topiramate",
               "carbimazole", "finasteride", "dutasteride", "phenytoin", "carbamazepine"}


def _has(drug: dict, names: set) -> bool:
    text = interaction_rules._name_text(drug)
    return any(interaction_rules._has_word(text, n) for n in names)


def _tag(*wanted):
    return lambda d: bool(interaction_classes.tags(d) & set(wanted))


def _named(names: set):
    return lambda d: _has(d, names)


# (id, diagnosis pattern, drug test, severity, title, what can happen, what to do, source)
DISEASE_RULES = [
    ("hf-nsaid", r"heart failure|\bhfr?ef\b|\bhfpef\b|\bchf\b|cardiomyopathy", _tag("nsaid"), "major",
     "NSAID in heart failure", "NSAIDs cause sodium and water retention and can worsen heart failure.",
     "Avoid; use paracetamol (acetaminophen) or another alternative.", "AGS Beers Criteria 2023; NSAID class labelling"),
    ("hf-ccb", r"heart failure|\bhfref\b|\bchf\b", _tag("nondhp_ccb"), "major",
     "Verapamil / diltiazem in heart failure", "Negative inotropic effect: can worsen heart failure with reduced ejection fraction.",
     "Avoid in reduced ejection fraction.", "AGS Beers Criteria 2023; AHA/ACC heart failure guideline 2022"),
    ("hf-tzd", r"heart failure|\bhfr?ef\b|\bchf\b", _named(_TZD), "major",
     "Glitazone in heart failure", "Fluid retention; can cause or worsen heart failure (boxed warning).",
     "Avoid in symptomatic heart failure.", "Pioglitazone / rosiglitazone label, boxed warning"),
    ("ckd-nsaid", r"chronic kidney|\bckd\b|renal (failure|impairment|insufficiency)|kidney (failure|disease)|nephropathy", _tag("nsaid"), "major",
     "NSAID in kidney disease", "NSAIDs reduce renal blood flow and can cause acute kidney injury.",
     "Avoid, especially below an eGFR of 30.", "KDIGO CKD guideline; AGS Beers Criteria 2023"),
    ("ulcer-nsaid", r"peptic ulcer|gastric ulcer|duodenal ulcer|\bgi bleed|gastrointestinal bleed|\bugib\b", _tag("nsaid"), "major",
     "NSAID with ulcer / GI bleeding history", "High risk of recurrent ulcer bleeding.",
     "Avoid; if unavoidable, add a proton pump inhibitor.", "NSAID class boxed warning"),
    ("ulcer-antithrombotic", r"peptic ulcer|gastric ulcer|duodenal ulcer|\bgi bleed|gastrointestinal bleed|\bugib\b",
     _tag("anticoagulant", "antiplatelet"), "moderate",
     "Antithrombotic with ulcer / GI bleeding history", "Higher risk of gastrointestinal bleeding.",
     "Confirm the indication; consider a proton pump inhibitor.", "ACC expert consensus on GI risk of antithrombotics"),
    ("htn-nsaid", r"hypertension|\bhtn\b|high blood pressure", _tag("nsaid"), "moderate",
     "NSAID in hypertension", "NSAIDs raise blood pressure and blunt most antihypertensives.",
     "Use the lowest dose for the shortest time and recheck blood pressure.", "NSAID class labelling"),
    ("cirrhosis-nsaid", r"cirrhosis|portal hypertension|varices|ascites", _tag("nsaid"), "major",
     "NSAID in cirrhosis", "Risk of renal failure, diuretic-resistant ascites and variceal bleeding.",
     "Avoid.", "AASLD / EASL guidance on decompensated cirrhosis"),
    ("asthma-bb-ns", r"asthma|bronchospasm", _named(_NONSELECTIVE_BB), "major",
     "Non-selective beta-blocker in asthma", "Can cause severe bronchospasm.",
     "Avoid; if a beta-blocker is essential use a cardioselective one with caution.", "GINA; beta-blocker labelling"),
    ("asthma-bb", r"asthma|bronchospasm", lambda d: bool(interaction_classes.tags(d) & {"beta_blocker"}) and not _has(d, _NONSELECTIVE_BB),
     "moderate", "Beta-blocker in asthma", "Even cardioselective beta-blockers can provoke bronchospasm.",
     "Use the lowest dose and monitor; keep a reliever available.", "GINA; beta-blocker labelling"),
    ("asthma-nsaid", r"asthma", _tag("nsaid"), "possible",
     "NSAID in asthma", "Aspirin-exacerbated respiratory disease affects some patients with asthma.",
     "Ask about previous reactions to aspirin or NSAIDs.", "NSAID class labelling"),
    ("copd-bb-ns", r"\bcopd\b|chronic obstructive|emphysema", _named(_NONSELECTIVE_BB), "moderate",
     "Non-selective beta-blocker in COPD", "Can worsen airflow obstruction.",
     "Prefer a cardioselective beta-blocker.", "GOLD report"),
    ("glaucoma-ach", r"glaucoma", _tag("anticholinergic"), "moderate",
     "Anticholinergic drug in glaucoma", "Can precipitate acute angle-closure in narrow-angle glaucoma.",
     "Avoid in narrow-angle glaucoma; confirm the type.", "Product labelling (contraindication)"),
    ("bph-ach", r"\bbph\b|prostat(ic|e) (hyper|enlarg)|urinary retention", _tag("anticholinergic"), "moderate",
     "Anticholinergic drug with urinary retention / BPH", "Can cause acute urinary retention.",
     "Avoid if possible.", "AGS Beers Criteria 2023"),
    ("dementia-ach", r"dementia|alzheimer|cognitive impairment|delirium", _tag("anticholinergic", "benzo", "z_drug"), "moderate",
     "Anticholinergic / sedative in cognitive impairment", "Worsens cognition and can cause delirium.",
     "Avoid.", "AGS Beers Criteria 2023"),
    ("dementia-antipsychotic", r"dementia|alzheimer", _tag("antipsychotic"), "major",
     "Antipsychotic in dementia", "Increased mortality and stroke in older adults with dementia (boxed warning).",
     "Avoid unless non-drug measures have failed and there is a risk of harm; review regularly.", "Antipsychotic class boxed warning"),
    ("falls-cns", r"\bfalls?\b|fracture|osteoporo", _tag("benzo", "z_drug", "opioid", "antipsychotic", "tca"), "moderate",
     "Sedating drug with falls / fracture history", "Raises the risk of falls and fractures.",
     "Avoid unless safer alternatives are not available; use the lowest dose.", "AGS Beers Criteria 2023"),
    ("seizure-threshold", r"epilep|seizure|convulsion", _named(_SEIZURE), "moderate",
     "Drug that lowers the seizure threshold", "Can provoke seizures.", "Avoid if an alternative exists.",
     "Product labelling (warnings)"),
    ("mg-fq", r"myasthenia", lambda d: bool(interaction_classes.tags(d) & {"fq"}) or _has(d, _AMINOGLYCOSIDES), "major",
     "Antibiotic that can worsen myasthenia gravis", "Can cause severe muscle weakness and respiratory failure.",
     "Avoid.", "Fluoroquinolone boxed warning; aminoglycoside labelling"),
    ("mg-bb", r"myasthenia", _tag("beta_blocker"), "moderate",
     "Beta-blocker in myasthenia gravis", "Can worsen muscle weakness.", "Use with caution and monitor.",
     "Myasthenia Gravis Foundation of America cautionary drug list"),
    ("longqt", r"long qt|qt prolong|torsades", _tag("qt_known"), "major",
     "QT-prolonging drug with a long QT", "Risk of torsades de pointes.",
     "Avoid; if essential, monitor the ECG and correct potassium and magnesium.", "CredibleMeds known-risk list"),
    ("gout-diuretic", r"\bgout", _tag("thiazide", "loop"), "moderate",
     "Diuretic in gout", "Raises uric acid and can precipitate attacks.",
     "Consider an alternative (e.g. losartan for hypertension).", "ACR gout guideline 2020"),
    ("dm-steroid", r"diabet|\bt[12]dm\b|\bdm\b", _named(_STEROIDS), "moderate",
     "Corticosteroid in diabetes", "Raises blood glucose.", "Monitor glucose more often and adjust treatment.",
     "Corticosteroid labelling"),
    ("pd-d2", r"parkinson", lambda d: _has(d, _D2_BLOCKERS) or (bool(interaction_classes.tags(d) & {"antipsychotic"}) and not _has(d, _PD_SAFE_ANTIPSYCHOTICS)),
     "major", "Dopamine blocker in Parkinson's disease", "Worsens parkinsonian symptoms.",
     "Avoid; quetiapine, clozapine or pimavanserin are the exceptions among antipsychotics; domperidone for nausea.",
     "AGS Beers Criteria 2023"),
    ("g6pd", r"g6pd", _named(_G6PD), "major",
     "Oxidant drug in G6PD deficiency", "Can cause acute hemolysis.", "Avoid.", "Product labelling; CPIC G6PD guideline"),
    ("brady", r"bradycardia|heart block|\bav block|sick sinus", _tag("beta_blocker", "nondhp_ccb", "brady_other"), "major",
     "Rate-slowing drug with bradycardia / heart block", "Can cause severe bradycardia or complete heart block.",
     "Avoid without a pacemaker.", "Product labelling (contraindication)"),
]

# AGS Beers Criteria 2023, Table 2 (potentially inappropriate in adults 65+): the firmest entries only.
_BEERS = [
    (_tag("benzo"), "Benzodiazepine in an older adult", "Higher risk of cognitive impairment, delirium, falls and fractures.", "Avoid."),
    (_tag("z_drug"), "Z-drug hypnotic in an older adult", "Similar harms to benzodiazepines (delirium, falls, fractures), minimal benefit.", "Avoid."),
    (_tag("sedating_antihistamine"), "First-generation antihistamine in an older adult", "Strongly anticholinergic: confusion, dry mouth, constipation, retention.", "Avoid."),
    (_tag("tca"), "Tricyclic antidepressant in an older adult", "Strongly anticholinergic and sedating; orthostatic hypotension.", "Avoid."),
    (_named({"glyburide", "glibenclamide", "glimepiride", "chlorpropamide"}), "Long-acting sulfonylurea in an older adult",
     "Higher risk of prolonged hypoglycemia.", "Avoid; if a sulfonylurea is needed, prefer glipizide."),
    (_tag("muscle_relaxant"), "Skeletal muscle relaxant in an older adult", "Poorly tolerated: sedation, anticholinergic effects, fractures.", "Avoid."),
    (_named({"meperidine", "pethidine"}), "Meperidine in an older adult", "Neurotoxicity including delirium; not an effective oral analgesic.", "Avoid."),
    (_tag("barbiturate"), "Barbiturate in an older adult", "High rate of dependence; overdose at low doses.", "Avoid."),
    (_named({"nitrofurantoin"}), None, None, None),  # handled by the kidney rule
]

_ALLERGY_GROUPS = {
    "penicillin": lambda d: bool(re.search(r"cillin\b", interaction_rules._name_text(d))) or _class_has(d, "penicillin"),
    "cephalosporin": lambda d: bool(re.search(r"\bcef|\bceph", interaction_rules._name_text(d))) or _class_has(d, "cephalosporin"),
    "sulfa": lambda d: bool(re.search(r"\bsulfa(methoxazole|diazine|salazine|cetamide)", interaction_rules._name_text(d))) or _class_has(d, "sulfonamide anti"),
    "sulfonamide": lambda d: bool(re.search(r"\bsulfa(methoxazole|diazine|salazine|cetamide)", interaction_rules._name_text(d))),
    "nsaid": _tag("nsaid"),
    "aspirin": lambda d: _has(d, {"aspirin", "acetylsalicylic acid"}),
    "statin": _tag("statin"),
    "ace inhibitor": _tag("ace"),
    "opioid": _tag("opioid"),
    "macrolide": lambda d: _has(d, {"azithromycin", "clarithromycin", "erythromycin"}),
    "quinolone": _tag("fq"),
    "fluoroquinolone": _tag("fq"),
    "tetracycline": _tag("tetracycline"),
}


def _class_has(drug: dict, word: str) -> bool:
    return any(word in c.lower() for c in drug.get("classes") or [])


def _allergy_alerts(p: dict, drugs: list[dict]) -> list[dict]:
    out = []
    for allergy in p.get("allergies") or []:
        low = allergy.lower()
        for d in drugs:
            names = interaction_rules.ingredients(d)
            direct = any(n in low or (len(low) >= 4 and low in n) for n in names)
            group = next((g for g, test in _ALLERGY_GROUPS.items() if g in low and test(d)), None)
            cross = None
            if not direct and not group:
                if "penicillin" in low and _ALLERGY_GROUPS["cephalosporin"](d):
                    cross = "Cross-reactivity between penicillins and cephalosporins is uncommon (about 1-2%) but possible."
                elif "aspirin" in low and interaction_classes.tags(d) & {"nsaid"}:
                    cross = "Patients who react to aspirin often cross-react to other NSAIDs."
            if direct or group:
                out.append(_alert(
                    "allergy", f"allergy|{d['name'].lower()}|{_slug(allergy)}", "contraindicated", [d["name"]],
                    f"Recorded allergy: {allergy}", f"{d['name']} matches the recorded allergy.",
                    "Do not give unless the allergy has been ruled out.", "Patient's allergy list"))
            elif cross:
                out.append(_alert(
                    "allergy", f"allergy|{d['name'].lower()}|{_slug(allergy)}", "moderate", [d["name"]],
                    f"Possible cross-reaction: {allergy} allergy", cross,
                    "Check what the reaction was before giving.", "Patient's allergy list"))
    return out


# ---------------------------------------------------------------------------
# The quick check
# ---------------------------------------------------------------------------

def _interaction_alerts(entries: list[dict]) -> list[dict]:
    out = []
    for e in entries:
        quote = (e.get("quotes") or [{}])[0]
        detail = " ".join(x for x in (e.get("effect"), e.get("mechanism")) if x)
        out.append(_alert("interaction", _pair_key(e["drugs"]), e["severity"], e["drugs"], e.get("title") or "Interaction",
                          detail, e.get("management") or "", "; ".join(e.get("sources") or []), quote.get("text") or ""))
    return out


def quick_alerts(p: dict, drugs: list[dict]) -> list[dict]:
    """
    drugs: [{"name", "sections", "classes", "dose"}] -- the labels found for the patient's drugs.
    Every alert the fixed rules give, interactions included. No AI.
    """
    return interaction_alerts(drugs) + patient_alerts(p, drugs)


def interaction_alerts(drugs: list[dict]) -> list[dict]:
    """
    The drug-drug alerts for a list. Pairs come from the interaction
    database (interaction_db); a drug it does not hold is still checked
    against the others by the label rules, as before.
    """
    if len(drugs) < 2:
        return []
    known, items = set(), []
    for d in drugs:
        sections = d.get("sections") or {}
        e = interaction_db.resolve_any(d["name"], ALIASES.get(d["name"].lower()), sections.get("_generic"), sections.get("_name"))
        if e:
            known.add(d["name"])
            items.append({"id": e["id"], "label": d["name"]})
    entries = []
    if len(items) >= 2:
        for c in interaction_db.check(items, extras=False)["interactions"]:
            c = dict(c)
            c["title"] = c["title"] or "Interaction"
            c["effect"], c["mechanism"] = c["warning"], ("Probable mechanism: " + c["mechanism"] + "." if c["mechanism"] else "")
            entries.append(c)
    if len(known) < len(drugs):
        found = interaction_ai._all_findings(drugs)
        entries += [e for e in interaction_ai._build_result(None, drugs, found, "English")["interactions"]
                    if not set(e["drugs"]) <= known]
    return _interaction_alerts(entries)


def patient_alerts(p: dict, drugs: list[dict]) -> list[dict]:
    """The alerts that come from the patient's own facts (kidney, liver, pregnancy, age, allergy, diagnoses)."""
    alerts = []
    k = kidney(p)
    age = p.get("age")
    diagnoses = " ; ".join(p.get("diagnoses") or []).lower()
    for d in drugs:
        name, sections = d["name"], d.get("sections") or {}
        key_name = name.lower()

        # Kidney: the label's own renal sentence, when kidney function is reduced.
        if k["value"] is not None and k["value"] < 60:
            hit = _label_hit(sections, _DOSE_FIELDS, _RENAL_RE, adult=True)
            if hit:
                field, quote, grade = hit
                severe = k["value"] < 30
                # "Contraindicated in severe renal impairment" is only this patient's problem when theirs is severe.
                sev = "major" if (severe and grade in ("contra", "avoid")) else "moderate"
                alerts.append(_alert(
                    "renal", f"renal|{key_name}", sev, [name], f"Kidney function: check the dose ({k['basis']})",
                    "This drug's label has dosing or safety advice for reduced kidney function.",
                    "Compare the dose with the label advice below. A full review works out the adjustment.",
                    f"{name} label, {field}", quote))
            if _has(d, {"metformin"}):
                egfr = k["egfr"]
                if egfr < 30:
                    alerts.append(_alert("renal", f"renal-rule|{key_name}", "contraindicated", [name],
                                         f"Metformin contraindicated at eGFR {egfr}", "Risk of lactic acidosis.",
                                         "Stop metformin (contraindicated below an eGFR of 30).", "Metformin label, Contraindications"))
                elif egfr < 45:
                    alerts.append(_alert("renal", f"renal-rule|{key_name}", "major", [name],
                                         f"Metformin at eGFR {egfr}", "Risk of lactic acidosis rises as kidney function falls.",
                                         "Do not start at an eGFR of 30-45; if already taking it, reassess benefit and risk "
                                         "(many guidelines halve the dose).", "Metformin label, Dosage & Administration"))
            if interaction_classes.tags(d) & {"nsaid"} and k["value"] < 30:
                alerts.append(_alert("renal", f"renal-rule|{key_name}", "major", [name], f"NSAID with poor kidney function ({k['basis']})",
                                     "NSAIDs reduce renal blood flow and can cause acute kidney injury.",
                                     "Avoid below 30 mL/min.", "KDIGO CKD guideline; AGS Beers Criteria 2023"))
            if _has(d, {"nitrofurantoin"}) and k["value"] < 30:
                alerts.append(_alert("renal", f"renal-rule|{key_name}", "major", [name], "Nitrofurantoin with poor kidney function",
                                     "Ineffective in the urine and more toxic (neuropathy, lung toxicity).",
                                     "Avoid below a creatinine clearance of 30 mL/min.", "AGS Beers Criteria 2023"))

        # Liver.
        if p.get("liver"):
            hit = _label_hit(sections, _DOSE_FIELDS, _HEPATIC_RE, adult=(age or 18) >= 18)
            if hit:
                field, quote, grade = hit
                sev = "major" if (p["liver"] == "C" and grade in ("contra", "avoid")) else "moderate"
                alerts.append(_alert(
                    "hepatic", f"hepatic|{key_name}", sev, [name], f"Liver impairment (Child-Pugh {p['liver']}): check the dose",
                    "This drug's label has dosing or safety advice for hepatic impairment.",
                    "Compare the dose with the label advice below.", f"{name} label, {field}", quote))

        # Pregnancy.
        if p.get("pregnant"):
            tags = interaction_classes.tags(d)
            if tags & {"ace", "arb", "aliskiren"}:
                alerts.append(_alert("pregnancy", f"pregnancy|{key_name}", "contraindicated", [name], "Fetal toxicity in pregnancy",
                                     "Drugs acting on the renin-angiotensin system cause fetal injury and death (boxed warning).",
                                     "Stop as soon as pregnancy is detected and switch.", f"{name} label, boxed warning"))
            elif _has(d, _PREG_AVOID) or tags & {"tetracycline"}:
                hit = _label_hit(sections, ["Pregnancy", "Contraindications", "Warnings & Cautions", "Other Specific Populations"], _PREG_HARM_RE, need_action=False)
                alerts.append(_alert("pregnancy", f"pregnancy|{key_name}", "major", [name], "Known fetal risk in pregnancy",
                                     "This drug is known to harm the fetus.", "Avoid in pregnancy unless there is no alternative; "
                                     "seek specialist advice.", f"{name} label" + (f", {hit[0]}" if hit else ""), hit[1] if hit else ""))
            elif tags & {"nsaid"}:
                alerts.append(_alert("pregnancy", f"pregnancy|{key_name}", "major", [name], "NSAID in pregnancy",
                                     "From 20 weeks: fetal kidney problems and low amniotic fluid; from 30 weeks: premature closure of the ductus arteriosus.",
                                     "Avoid from 20 weeks; contraindicated in the third trimester.", "FDA Drug Safety Communication 2020; NSAID labelling"))
            else:
                hit = _label_hit(sections, ["Pregnancy", "Contraindications", "Other Specific Populations"], _PREG_HARM_RE, need_action=False)
                # Only a label that warns: most labels mention "teratogenic" just to say nothing was seen.
                if hit and (hit[2] in ("contra", "avoid") or _FETAL_HARM_RE.search(hit[1])):
                    sev = "major" if hit[2] == "contra" else "moderate"
                    alerts.append(_alert("pregnancy", f"pregnancy|{key_name}", sev, [name], "Pregnancy: label warning",
                                         "The label describes a risk in pregnancy.", "Weigh benefit against risk; consider an alternative.",
                                         f"{name} label, {hit[0]}", hit[1]))

        # Older adults.
        if age is not None and age >= 65:
            for test, title, detail, action in _BEERS:
                if title and test(d):
                    alerts.append(_alert("age", f"age|{key_name}", "moderate", [name], title, detail, action,
                                         "AGS Beers Criteria 2023"))
                    break
        # Children.
        if age is not None and age < 18:
            tags = interaction_classes.tags(d)
            child = None
            if _has(d, {"aspirin", "acetylsalicylic acid"}):
                child = ("major", "Aspirin in a child", "Risk of Reye's syndrome.",
                         "Avoid under 16-18 years unless specifically indicated (e.g. Kawasaki disease).", "Aspirin labelling (Reye's syndrome warning)")
            elif _has(d, {"codeine", "tramadol"}) and age < 12:
                child = ("contraindicated", "Codeine / tramadol under 12 years", "Ultra-rapid metabolism can cause fatal respiratory depression.",
                         "Contraindicated under 12 years.", "FDA Drug Safety Communication 2017; product labelling")
            elif tags & {"tetracycline"} and age < 8:
                child = ("major", "Tetracycline under 8 years", "Permanent tooth discoloration and enamel hypoplasia.",
                         "Avoid under 8 years unless there is no alternative.", "Tetracycline class labelling")
            elif tags & {"fq"}:
                child = ("moderate", "Fluoroquinolone in a child", "More joint and tendon adverse events than comparators in children.",
                         "Reserve for infections with no safer alternative.", "Fluoroquinolone labelling, Pediatric Use")
            if child:
                alerts.append(_alert("age", f"age-rule|{key_name}", child[0], [name], child[1], child[2], child[3], child[4]))
            hit = _label_hit(sections, ["Pediatric Use", "Contraindications", "Other Specific Populations"], _PEDS_RE, need_action=False)
            if hit:
                sev = "major" if hit[2] == "contra" else "possible"
                alerts.append(_alert("age", f"age|{key_name}", sev, [name], "Use in children: label statement",
                                     "The label limits or does not establish use in children.",
                                     "Check the approved age range and a pediatric dosing reference.", f"{name} label, {hit[0]}", hit[1]))

        # Diagnoses.
        if diagnoses:
            for rid, pattern, test, sev, title, detail, action, source in DISEASE_RULES:
                if re.search(pattern, diagnoses, re.I) and test(d):
                    alerts.append(_alert("disease", f"disease|{key_name}|{rid}", sev, [name], title, detail, action, source))

    alerts += _allergy_alerts(p, drugs)
    # A specific kidney rule says more than the same drug's generic label note.
    ruled = {a["drugs"][0] for a in alerts if a["key"].startswith("renal-rule|")}
    return [a for a in alerts if not (a["key"].startswith("renal|") and a["drugs"][0] in ruled)]


def sort_alerts(alerts: list[dict]) -> list[dict]:
    return sorted(alerts, key=lambda a: (-RANK.get(a["severity"], 0), a["type"] != "interaction", a["title"]))


def apply_dismissals(p: dict, alerts: list[dict]) -> list[dict]:
    """Marks each alert dismissed (with its reason) unless its severity has risen since it was dismissed."""
    dismissed = p.get("dismissed") or {}
    for a in alerts:
        d = dismissed.get(a["key"])
        a["dismissed"] = bool(d) and RANK.get(a["severity"], 0) <= RANK.get(d.get("severity"), 0)
        a["dismiss_reason"] = d.get("reason") if a["dismissed"] else None
    return alerts


def counts(alerts: list[dict]) -> dict:
    out = {}
    for a in alerts:
        if not a.get("dismissed"):
            out[a["severity"]] = out.get(a["severity"], 0) + 1
    return out


# ---------------------------------------------------------------------------
# The AI dose review
# ---------------------------------------------------------------------------

_REVIEW_FIELDS = [("Dosage & Administration", 2600), ("Contraindications", 900), ("Warnings & Cautions", 1500),
                  ("Other Specific Populations", 1500), ("Geriatric Use", 600), ("Pediatric Use", 600), ("Pregnancy", 700)]


def _label_text(sections: dict, scale: float) -> str:
    parts = []
    for field, limit in _REVIEW_FIELDS:
        data = sections.get(field) or {}
        text = "\n".join((data.get("bullets") or []) + (data.get("tables") or []))
        if not text:
            continue
        limit = max(300, int(limit * scale))
        if len(text) > limit:
            text = text[:limit].rsplit(" ", 1)[0] + " [...]"
        parts.append(f"-- {field} --\n{text}")
    return "\n".join(parts) or "(no dosing sections in this label)"


def _patient_text(p: dict) -> str:
    k = kidney(p)
    lines = [
        f"Age: {p['age']:g} years" if p.get("age") is not None else "Age: not given",
        f"Sex: {'female' if p.get('sex') == 'F' else 'male' if p.get('sex') == 'M' else 'not given'}",
        f"Weight: {p['weight']:g} kg" if p.get("weight") else "Weight: not given",
        f"Kidney function: {k['basis']}" + (f"; eGFR {k['egfr']}" if k["crcl"] is not None else "") if k["value"] is not None
        else "Kidney function: not known (no creatinine, age or sex)",
        f"Liver: Child-Pugh {p['liver']}" if p.get("liver") else "Liver: no impairment recorded",
        "Pregnant: yes" if p.get("pregnant") else "",
        "Allergies: " + ", ".join(p["allergies"]) if p.get("allergies") else "Allergies: none recorded",
        "Diagnoses: " + "; ".join(p["diagnoses"]) if p.get("diagnoses") else "Diagnoses: none recorded",
        "Complaints: " + "; ".join(p["complaints"]) if p.get("complaints") else "Complaints: none recorded",
    ]
    return "\n".join(x for x in lines if x)


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def dose_review(p: dict, drugs: list[dict], language: str) -> dict:
    """
    Blocking. Each drug's dose against its own label, for this patient.
    Returns {"alerts": [...], "ok": [{"drug", "note"}], "summary", "missing": [...]}.
    """
    scale = min(1.0, 6 / max(1, len(drugs)))
    material = "\n\n".join(
        f"== {d['name']} ==\nDose as entered: {d.get('dose') or '(not entered)'}\n{_label_text(d['sections'], scale)}" for d in drugs
    )
    names = [d["name"] for d in drugs]
    system = (
        "You review a patient's medication list for a clinician. For EACH drug you get the dose as entered and "
        "text from that drug's own official FDA label. Judge each drug for THIS patient using ONLY the label text "
        "given and the patient facts -- never your own memorized knowledge of doses.\n"
        "For each drug decide a status:\n"
        "- \"ok\": the entered dose is within the label's dosing for this patient (kidney, liver, age, weight).\n"
        "- \"adjust\": the label calls for a different dose or interval for this patient (e.g. renal dose "
        "reduction, hepatic impairment, older adult, above the maximum dose). Say the dose the label gives.\n"
        "- \"avoid\": the label contraindicates or says not to use it in this patient (kidney function, liver, "
        "pregnancy, a diagnosis, age).\n"
        "- \"check\": the dose was not entered, cannot be read, or the label text given does not cover this "
        "patient's situation. Say what to check.\n"
        "\"advice\" is one or two plain sentences saying exactly what to do, with numbers from the label. "
        "\"reason\" says why for this patient in one sentence. \"quote\" is ONE sentence copied word for word "
        "from that drug's label text supporting the advice (empty if none).\n"
        "Also list in \"complaints\" any of the patient's complaints that one of the drugs' label text names as "
        "a possible effect of that drug (only when the label text given says so).\n"
        "In \"missing\" list patient facts that are absent and would change the advice (e.g. weight, creatinine).\n"
        f"Write advice, reason, note and summary in {language}; quotes stay in the label's own words.\n"
        "Reply with ONLY a JSON object, no markdown fences:\n"
        '{"drugs": [{"drug": "<exact name>", "status": "ok|adjust|avoid|check", "advice": "...", "reason": "...", "quote": "..."}],\n'
        ' "complaints": [{"complaint": "...", "drug": "<exact name>", "note": "..."}],\n'
        ' "missing": ["..."], "summary": "two sentences: the most important changes to make"}\n'
        f"Use these exact drug names: {', '.join(names)}."
    )
    user = f"PATIENT:\n{_patient_text(p)}\n\nMEDICATIONS AND LABEL TEXT:\n{material}"
    try:
        response = client.messages.create(
            model=pick(CLAUDE_MODEL), thinking={"type": "disabled"}, max_tokens=4000, system=system,
            messages=[{"role": "user", "content": user}],
        )
    except Exception:
        logger.exception("Dose review AI request failed")
        raise PatientError("The AI service didn't respond properly. Please try again in a moment.")
    try:
        cost_ledger.record_claude_response("patient_review", response)
    except Exception:
        logger.exception("Cost ledger logging failed (non-fatal)")
    raw = "".join(b.text for b in response.content if b.type == "text").strip()
    data = interaction_ai._parse_json(raw)
    if not isinstance(data, dict):
        raise PatientError("The AI's reply came back in an unreadable format. Please try again.")

    by_name = {d["name"].lower(): d for d in drugs}
    alerts, ok = [], []
    for item in data.get("drugs") or []:
        if not isinstance(item, dict):
            continue
        d = by_name.get(str(item.get("drug") or "").strip().lower())
        if d is None:
            continue
        status = item.get("status") if item.get("status") in ("ok", "adjust", "avoid", "check") else "check"
        advice, reason = _str(item.get("advice"), 500), _str(item.get("reason"), 400)
        # A quote is kept only if it really is in that drug's label.
        quote = _str(item.get("quote"), 500)
        label_norm = _norm(" ".join(b for _, b in _bullets(d["sections"], [f for f, _ in _REVIEW_FIELDS])))
        if quote and _norm(quote)[:160] not in label_norm:
            quote = ""
        if status == "ok":
            ok.append({"drug": d["name"], "note": advice or reason})
            continue
        sev = {"avoid": "major", "adjust": "moderate", "check": "possible"}[status]
        title = {"avoid": "Avoid in this patient", "adjust": "Adjust the dose", "check": "Check the dose"}[status]
        alerts.append(_alert("dose", f"dose|{d['name'].lower()}", sev, [d["name"]], title, reason, advice,
                             f"{d['name']} label (AI review)", quote))
    for item in data.get("complaints") or []:
        if not isinstance(item, dict):
            continue
        d = by_name.get(str(item.get("drug") or "").strip().lower())
        complaint = _str(item.get("complaint"), 120)
        if d is None or not complaint:
            continue
        alerts.append(_alert("complaint", f"complaint|{d['name'].lower()}|{_slug(complaint)}", "possible", [d["name"]],
                             f"“{complaint}” may be a drug effect", _str(item.get("note"), 400),
                             "Consider whether the complaint started after this drug.", f"{d['name']} label (AI review)"))
    return {
        "alerts": alerts, "ok": ok, "summary": _str(data.get("summary"), 600),
        "missing": [_str(m, 160) for m in (data.get("missing") or []) if m][:6],
    }


# ---------------------------------------------------------------------------
# A printable review
# ---------------------------------------------------------------------------

def report_text(p: dict, alerts: list[dict], review: dict | None, unresolved: list[str] = ()) -> str:
    k = kidney(p)
    lines = [f"Patient: {p['label']}", _patient_text(p), "", "MEDICATIONS"]
    lines += [f"- {d['name']}" + (f": {d['dose']}" if d.get("dose") else "") for d in p["drugs"]] or ["- none"]
    if review and review.get("summary"):
        lines += ["", "SUMMARY", review["summary"]]
    active = [a for a in alerts if not a.get("dismissed")]
    lines += ["", f"ALERTS ({len(active)})"]
    if unresolved:  # their FDA label couldn't be read: silence here must not look like "safe"
        lines.append(f"NOT CHECKED: {', '.join(unresolved)}. The alerts don't cover {'it' if len(unresolved) == 1 else 'them'}.")
    for a in active:
        lines.append(f"\n[{a['severity'].upper()}] {' + '.join(a['drugs'])}: {a['title']}")
        for label, key in (("What can happen", "detail"), ("What to do", "action"), ("Source", "source")):
            if a.get(key):
                lines.append(f"{label}: {a[key]}")
        if a.get("quote"):
            lines.append(f"Label says: “{a['quote']}”")
    if not active:
        lines.append("None from the drugs that were checked." if unresolved else "None.")
    quiet = [a for a in alerts if a.get("dismissed")]
    if quiet:
        lines += ["", "DISMISSED"] + [f"- {' + '.join(a['drugs'])}: {a['title']} ({a.get('dismiss_reason') or 'no reason'})" for a in quiet]
    if review and review.get("ok"):
        lines += ["", "DOSES WITHIN THE LABEL"] + [f"- {o['drug']}: {o['note']}" for o in review["ok"]]
    lines += ["", "Based on FDA labels, fixed interaction and prescribing rules, and (for a full review) an AI reading "
              "of the labels. It supports, and does not replace, clinical judgment."]
    return "\n".join(lines)
