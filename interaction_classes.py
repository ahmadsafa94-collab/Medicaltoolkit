"""
Class-based interaction detection for the checker -- the part that does not
depend on a label naming the other drug.

1. Pharmacodynamic class rules (pd_findings): combinations that are
   dangerous because of what the drugs DO, which labels rarely spell out
   drug by drug -- QT prolongation, serotonin syndrome, bleeding, opioids
   with other CNS depressants, hyperkalemia, the "triple whammy" on the
   kidneys, anticholinergic burden, hypoglycemia, bradycardia, chelation,
   and two drugs of the same class (duplicate therapy).

2. Class-aware label matching (label_class_findings): a label sentence that
   names a CLASS ("avoid NSAIDs", "strong CYP3A4 inhibitors", "other
   serotonergic drugs") is matched to every other drug on the list that is
   in that class, and a sentence naming the other drug itself is quoted.
   The severity suggested comes from the sentence's own wording.

A drug's classes ("tags") come from its ingredient names (curated lists
below), its FDA label / NIH RxClass classes (interaction_ai.add_drug_classes)
and, for CYP/P-gp roles, the FDA table (interaction_rules). Nothing here is
AI: same drugs in, same findings out.

Each finding: {"drugs": [names], "severity": one of SEVERITIES, "title",
"mechanism", "effect", "management", "source", "quote" (optional),
"floor": bool -- True when the severity is an established minimum the AI
may raise but not lower}.
"""

import re

import interaction_rules as rules

SEVERITIES = ["possible", "minor", "moderate", "major", "contraindicated"]
RANK = {s: i for i, s in enumerate(SEVERITIES)}


def _s(*names):
    return frozenset(names)


# ---------------------------------------------------------------------
# Classes by ingredient name
# ---------------------------------------------------------------------

NAMES = {
    "anticoagulant": _s("warfarin", "acenocoumarol", "phenprocoumon", "apixaban", "rivaroxaban", "edoxaban",
                        "dabigatran", "heparin", "enoxaparin", "dalteparin", "tinzaparin", "fondaparinux",
                        "argatroban", "bivalirudin"),
    "antiplatelet": _s("aspirin", "acetylsalicylic acid", "clopidogrel", "prasugrel", "ticagrelor", "ticlopidine",
                       "dipyridamole", "cilostazol", "vorapaxar", "cangrelor", "eptifibatide", "tirofiban"),
    "nsaid": _s("ibuprofen", "naproxen", "diclofenac", "ketorolac", "celecoxib", "etoricoxib", "meloxicam",
                "indomethacin", "piroxicam", "ketoprofen", "dexketoprofen", "etodolac", "nabumetone", "sulindac",
                "flurbiprofen", "oxaprozin", "mefenamic acid", "diflunisal", "fenoprofen", "tolmetin", "lornoxicam",
                "aceclofenac", "nimesulide"),
    "ssri": _s("fluoxetine", "sertraline", "paroxetine", "citalopram", "escitalopram", "fluvoxamine", "vilazodone"),
    "snri": _s("venlafaxine", "desvenlafaxine", "duloxetine", "milnacipran", "levomilnacipran"),
    "tca": _s("amitriptyline", "nortriptyline", "imipramine", "desipramine", "clomipramine", "doxepin",
              "trimipramine", "protriptyline", "amoxapine"),
    "maoi": _s("phenelzine", "tranylcypromine", "isocarboxazid", "selegiline", "rasagiline", "safinamide",
               "linezolid", "methylene blue", "procarbazine"),
    "triptan": _s("sumatriptan", "rizatriptan", "zolmitriptan", "eletriptan", "naratriptan", "almotriptan",
                  "frovatriptan"),
    "opioid": _s("morphine", "codeine", "dihydrocodeine", "hydrocodone", "hydromorphone", "oxycodone", "oxymorphone",
                 "fentanyl", "sufentanil", "remifentanil", "alfentanil", "methadone", "meperidine", "pethidine",
                 "tramadol", "tapentadol", "buprenorphine", "levorphanol", "butorphanol", "nalbuphine",
                 "pentazocine"),
    "benzo": _s("alprazolam", "lorazepam", "diazepam", "clonazepam", "chlordiazepoxide", "temazepam", "triazolam",
                "midazolam", "oxazepam", "clorazepate", "estazolam", "flurazepam", "quazepam", "bromazepam",
                "nitrazepam", "clobazam", "remimazolam"),
    "gabapentinoid": _s("gabapentin", "pregabalin", "mirogabalin"),
    "z_drug": _s("zolpidem", "zopiclone", "eszopiclone", "zaleplon"),
    "barbiturate": _s("phenobarbital", "butalbital", "secobarbital", "pentobarbital", "primidone"),
    "sedating_antihistamine": _s("diphenhydramine", "hydroxyzine", "promethazine", "doxylamine", "chlorpheniramine",
                                 "dimenhydrinate", "cyproheptadine", "meclizine"),
    "antipsychotic": _s("haloperidol", "chlorpromazine", "quetiapine", "olanzapine", "clozapine", "risperidone",
                        "paliperidone", "aripiprazole", "ziprasidone", "lurasidone", "asenapine", "iloperidone",
                        "brexpiprazole", "cariprazine", "thioridazine", "fluphenazine", "perphenazine",
                        "trifluoperazine", "loxapine", "pimozide", "amisulpride", "sulpiride"),
    "muscle_relaxant": _s("cyclobenzaprine", "carisoprodol", "methocarbamol", "metaxalone", "baclofen", "tizanidine",
                          "orphenadrine", "chlorzoxazone"),
    "ace": _s("benazepril", "captopril", "enalapril", "enalaprilat", "fosinopril", "lisinopril", "moexipril",
              "perindopril", "quinapril", "ramipril", "trandolapril", "zofenopril", "cilazapril"),
    "arb": _s("losartan", "valsartan", "irbesartan", "candesartan", "olmesartan", "telmisartan", "eprosartan",
              "azilsartan"),
    "aliskiren": _s("aliskiren"),
    "k_sparing": _s("spironolactone", "eplerenone", "amiloride", "triamterene", "finerenone"),
    # Full names only: "losartan potassium" is not a potassium supplement.
    "potassium": _s("potassium chloride", "potassium citrate", "potassium bicarbonate", "potassium gluconate",
                    "potassium acetate", "potassium phosphate"),
    "k_raising_other": _s("trimethoprim", "heparin", "cyclosporine", "ciclosporin", "tacrolimus", "drospirenone",
                          "pentamidine"),
    "thiazide": _s("hydrochlorothiazide", "chlorthalidone", "indapamide", "metolazone", "chlorothiazide",
                   "bendroflumethiazide"),
    "loop": _s("furosemide", "bumetanide", "torsemide", "ethacrynic acid"),
    "lithium": _s("lithium"),
    "methotrexate": _s("methotrexate"),
    "trimethoprim": _s("trimethoprim"),
    "beta_blocker": _s("atenolol", "metoprolol", "propranolol", "bisoprolol", "carvedilol", "nebivolol", "labetalol",
                       "nadolol", "sotalol", "timolol", "pindolol", "acebutolol", "betaxolol", "esmolol",
                       "oxprenolol", "celiprolol"),
    "nondhp_ccb": _s("verapamil", "diltiazem"),
    "brady_other": _s("digoxin", "amiodarone", "ivabradine", "dronedarone"),
    "insulin": _s("insulin"),
    "sulfonylurea": _s("glipizide", "glyburide", "glibenclamide", "glimepiride", "gliclazide", "tolbutamide",
                       "chlorpropamide", "tolazamide"),
    "meglitinide": _s("repaglinide", "nateglinide"),
    "fq": _s("ciprofloxacin", "levofloxacin", "moxifloxacin", "ofloxacin", "gemifloxacin", "delafloxacin",
             "norfloxacin"),
    "tetracycline": _s("doxycycline", "minocycline", "tetracycline", "demeclocycline", "omadacycline", "sarecycline"),
    "levothyroxine": _s("levothyroxine", "liothyronine"),
    "cation": _s("calcium carbonate", "calcium citrate", "calcium acetate", "ferrous sulfate", "ferrous fumarate",
                 "ferrous gluconate", "iron", "polysaccharide iron", "magnesium hydroxide", "magnesium oxide",
                 "magnesium citrate", "aluminum hydroxide", "zinc", "zinc sulfate", "sucralfate", "sevelamer",
                 "lanthanum"),
    "statin": _s("atorvastatin", "simvastatin", "rosuvastatin", "pravastatin", "lovastatin", "fluvastatin",
                 "pitavastatin"),
    "ppi": _s("omeprazole", "esomeprazole", "lansoprazole", "dexlansoprazole", "pantoprazole", "rabeprazole"),
    "pde5": _s("sildenafil", "tadalafil", "vardenafil", "avanafil"),
    "nitrate": _s("nitroglycerin", "glyceryl trinitrate", "isosorbide mononitrate", "isosorbide dinitrate",
                  "amyl nitrite"),
    "riociguat": _s("riociguat"),
    "clopidogrel": _s("clopidogrel"),
    "omeprazole_like": _s("omeprazole", "esomeprazole"),
    "allopurinol": _s("allopurinol"),
    "thiopurine": _s("azathioprine", "mercaptopurine"),
    "other_serotonergic": _s("tramadol", "tapentadol", "meperidine", "pethidine", "methadone", "fentanyl",
                             "dextromethorphan", "lithium", "buspirone", "trazodone", "nefazodone", "mirtazapine",
                             "vortioxetine", "st. john's wort", "st john's wort", "hypericum", "ondansetron",
                             "granisetron", "cyclobenzaprine", "amphetamine", "dextroamphetamine",
                             "lisdexamfetamine", "methamphetamine", "tryptophan", "fenfluramine"),
    # Known risk of torsades de pointes (the CredibleMeds "Known Risk" category).
    "qt_known": _s("amiodarone", "anagrelide", "arsenic trioxide", "azithromycin", "chloroquine", "chlorpromazine",
                   "cilostazol", "ciprofloxacin", "citalopram", "clarithromycin", "cocaine", "disopyramide",
                   "dofetilide", "domperidone", "donepezil", "dronedarone", "droperidol", "erythromycin",
                   "escitalopram", "flecainide", "fluconazole", "haloperidol", "hydroxychloroquine", "ibutilide",
                   "levofloxacin", "levosulpiride", "methadone", "moxifloxacin", "ondansetron", "oxaliplatin",
                   "papaverine", "pentamidine", "pimozide", "procainamide", "propofol", "quinidine", "roxithromycin",
                   "sevoflurane", "sotalol", "sulpiride", "terlipressin", "thioridazine", "vandetanib"),
}

# Anticholinergic Cognitive Burden scale (Boustani et al. 2008, 2012 update).
ACB = {
    **{n: 3 for n in ("amitriptyline", "amoxapine", "atropine", "benztropine", "chlorpheniramine", "chlorpromazine",
                      "clemastine", "clomipramine", "clozapine", "darifenacin", "desipramine", "dicyclomine",
                      "dimenhydrinate", "diphenhydramine", "doxepin", "doxylamine", "fesoterodine", "flavoxate",
                      "hydroxyzine", "hyoscyamine", "imipramine", "meclizine", "methocarbamol", "nortriptyline",
                      "olanzapine", "orphenadrine", "oxybutynin", "paroxetine", "perphenazine", "promethazine",
                      "propantheline", "quetiapine", "scopolamine", "solifenacin", "thioridazine", "tolterodine",
                      "trifluoperazine", "trihexyphenidyl", "trimipramine", "trospium")},
    **{n: 2 for n in ("amantadine", "belladonna", "carbamazepine", "cyclobenzaprine", "cyproheptadine", "loxapine",
                      "meperidine", "methotrimeprazine", "molindone", "nefopam", "oxcarbazepine", "pimozide")},
    **{n: 1 for n in ("alprazolam", "aripiprazole", "atenolol", "bupropion", "captopril", "cetirizine",
                      "chlorthalidone", "cimetidine", "clorazepate", "codeine", "colchicine", "desloratadine",
                      "diazepam", "digoxin", "dipyridamole", "fentanyl", "furosemide", "fluvoxamine", "haloperidol",
                      "hydralazine", "hydrocortisone", "isosorbide", "levocetirizine", "loperamide", "loratadine",
                      "metoprolol", "morphine", "nifedipine", "prednisone", "quinidine", "ranitidine", "risperidone",
                      "theophylline", "trazodone", "triamterene", "venlafaxine", "warfarin")},
}

# The same classes from FDA label / RxClass class names.
_CLASS_PATTERNS = {
    "nsaid": r"nonsteroidal anti-?inflammatory|anti-?inflammatory and antirheumatic products, non-?steroids",
    "ssri": r"selective serotonin reuptake inhibitor",
    "snri": r"serotonin and norepinephrine reuptake inhibitor",
    "tca": r"tricyclic antidepressant|non-selective monoamine reuptake inhibitor",
    "maoi": r"monoamine oxidase inhibitor",
    "opioid": r"opioid agonist|opioid analgesic|natural opium alkaloid|phenylpiperidine derivative",
    "benzo": r"benzodiazepine(?! antagonist)",
    "anticoagulant": r"anticoagulant|factor xa inhibitor|direct thrombin inhibitor|vitamin k antagonist|heparin group",
    "antiplatelet": r"platelet aggregation inhibitor|p2y12",
    "ace": r"angiotensin[- ]converting enzyme inhibitor|ace inhibitors",
    "arb": r"angiotensin (2|ii) receptor (antagonist|blocker)",
    "k_sparing": r"potassium[- ]sparing|aldosterone antagonist|mineralocorticoid receptor antagonist",
    "thiazide": r"thiazide",
    "loop": r"loop diuretic|sulfonamides, plain|high-ceiling diuretic",
    "beta_blocker": r"beta[- ]?adrenergic blocker|beta blocking agent",
    "statin": r"hmg-?coa reductase inhibitor",
    "ppi": r"proton pump inhibitor",
    "sulfonylurea": r"sulfonylurea",
    "insulin": r"\binsulins?\b(?! secretagogue)|insulin analog",
    "fq": r"fluoroquinolone|\bquinolone",
    "antipsychotic": r"antipsychotic",
    "tetracycline": r"tetracycline-class|\btetracyclines\b",
}
_CLASS_RES = {tag: re.compile(p, re.I) for tag, p in _CLASS_PATTERNS.items()}

LABELS = {
    "anticoagulant": "an anticoagulant", "antiplatelet": "an antiplatelet drug", "nsaid": "an NSAID",
    "ssri": "an SSRI", "snri": "an SNRI", "tca": "a tricyclic antidepressant", "maoi": "an MAO inhibitor",
    "triptan": "a triptan", "opioid": "an opioid", "benzo": "a benzodiazepine", "gabapentinoid": "a gabapentinoid",
    "z_drug": "a Z-drug hypnotic", "barbiturate": "a barbiturate", "sedating_antihistamine": "a sedating antihistamine",
    "antipsychotic": "an antipsychotic", "muscle_relaxant": "a centrally acting muscle relaxant",
    "ace": "an ACE inhibitor", "arb": "an ARB", "aliskiren": "a renin inhibitor", "k_sparing": "a potassium-sparing diuretic",
    "potassium": "a potassium supplement", "k_raising_other": "a drug that raises potassium",
    "thiazide": "a thiazide diuretic", "loop": "a loop diuretic", "diuretic": "a diuretic", "lithium": "lithium",
    "beta_blocker": "a beta-blocker", "nondhp_ccb": "a rate-limiting calcium channel blocker",
    "brady_other": "a drug that slows the heart", "insulin": "insulin", "sulfonylurea": "a sulfonylurea",
    "meglitinide": "a meglitinide", "hypoglycemic": "a glucose-lowering drug that can cause hypoglycemia",
    "fq": "a fluoroquinolone", "statin": "a statin", "ppi": "a proton pump inhibitor", "serotonergic": "serotonergic",
    "cns_depressant": "a CNS depressant", "qt": "a QT-prolonging drug", "qt_known": "a drug with known risk of torsades",
    "anticholinergic": "anticholinergic", "raas": "a renin-angiotensin system blocker", "tetracycline": "a tetracycline",
    "cation": "a product containing calcium, iron, magnesium, aluminium or zinc",
}


def _ingredient_text(drug: dict) -> str:
    return rules._name_text(drug)


def tags(drug: dict) -> set[str]:
    """Every class tag this drug carries (cached on the drug dict)."""
    if "_tags" in drug:
        return drug["_tags"]
    text = _ingredient_text(drug)
    found = {tag for tag, names in NAMES.items() if any(rules._has_word(text, n) for n in names)}
    for c in drug.get("classes") or []:
        cls = c.split(": ", 1)[-1]
        found |= {tag for tag, rx in _CLASS_RES.items() if rx.search(cls)}
    # Derived groups.
    if found & {"thiazide", "loop", "k_sparing"}:
        found.add("diuretic")
    if found & {"ace", "arb", "aliskiren"}:
        found.add("raas")
    if found & {"insulin", "sulfonylurea", "meglitinide"}:
        found.add("hypoglycemic")
    if found & {"ssri", "snri", "tca", "maoi", "triptan", "other_serotonergic"}:
        found.add("serotonergic")
    if found & {"opioid", "benzo", "gabapentinoid", "z_drug", "barbiturate", "sedating_antihistamine",
                "antipsychotic", "muscle_relaxant"}:
        found.add("cns_depressant")
    if "qt_known" in found or rules._qt_in_label(drug):
        found.add("qt")
    if acb_score(drug) >= 2:  # a score of 1 (warfarin, furosemide...) is too weak to match "anticholinergic drugs"
        found.add("anticholinergic")
    drug["_tags"] = found
    return found


def acb_score(drug: dict) -> int:
    text = _ingredient_text(drug)
    return max((score for n, score in ACB.items() if rules._has_word(text, n)), default=0)


def _atc_classes(drug: dict) -> set[str]:
    out = set()
    for c in drug.get("classes") or []:
        c = c.split(": ", 1)[-1]
        if c.endswith("(ATC)"):
            out.add(c[: -len("(ATC)")].strip().lower())
    return out


# ---------------------------------------------------------------------
# 1. Pharmacodynamic class rules
# ---------------------------------------------------------------------

def _f(drugs, severity, title, mechanism, effect, management, source, floor=True):
    return {"drugs": [d["name"] for d in drugs], "severity": severity, "title": title, "mechanism": mechanism,
            "effect": effect, "management": management, "source": source, "floor": floor}


def _either(ta: set, tb: set, a_tags, b_tags) -> bool:
    """One drug has a tag from a_tags and the other one from b_tags."""
    return bool((ta & a_tags) and (tb & b_tags)) or bool((tb & a_tags) and (ta & b_tags))


_SEDATIVES = {"benzo", "gabapentinoid", "z_drug", "barbiturate", "sedating_antihistamine", "antipsychotic",
              "muscle_relaxant"}
# Same-class pairs reported as duplicate therapy (more specific rules come first).
_DUPLICATE_TAGS = ["ssri", "snri", "tca", "nsaid", "ace", "arb", "statin", "ppi", "benzo", "z_drug",
                   "antipsychotic", "sulfonylurea", "beta_blocker", "gabapentinoid", "triptan", "fq",
                   "k_sparing", "thiazide", "loop", "tetracycline", "nondhp_ccb"]


def _pair_rules(a: dict, b: dict) -> list[dict]:
    ta, tb = tags(a), tags(b)
    pair = [a, b]
    out = []
    add = out.append

    # Serotonin syndrome
    if _either(ta, tb, {"maoi"}, {"serotonergic"}) and not ({"maoi"} <= ta and {"maoi"} <= tb):
        add(_f(pair, "contraindicated", "Serotonin syndrome",
               "An MAO inhibitor blocks serotonin breakdown while the other drug adds serotonin activity.",
               "Serotonin syndrome: agitation, fever, muscle rigidity and clonus; can be fatal.",
               "Do not combine. Allow a washout (usually 14 days after stopping an MAOI; 5 weeks after fluoxetine).",
               "Class rule: serotonin syndrome (MAO inhibitor + serotonergic drug)"))
    elif "serotonergic" in ta and "serotonergic" in tb:
        add(_f(pair, "moderate", "Serotonin syndrome",
               "Both drugs increase serotonin activity (additive).",
               "Serotonin syndrome: agitation, tremor, sweating, fever, clonus, diarrhoea.",
               "Use only if needed; watch for serotonin syndrome, especially when starting or raising a dose.",
               "Class rule: two serotonergic drugs"))

    # Bleeding
    if "anticoagulant" in ta and "anticoagulant" in tb:
        add(_f(pair, "major", "Bleeding (two anticoagulants)",
               "Two anticoagulants: additive anticoagulation.",
               "Major bleeding.",
               "Avoid, except briefly while switching or bridging under a plan.",
               "Class rule: duplicate anticoagulation"))
    elif _either(ta, tb, {"anticoagulant"}, {"antiplatelet"}):
        add(_f(pair, "major", "Bleeding",
               "Anticoagulant plus antiplatelet: two different ways of stopping clotting (additive).",
               "Higher risk of major and GI bleeding.",
               "Use only with a clear indication (e.g. recent stent) and for the shortest time; watch for bleeding; "
               "consider a PPI for the stomach.",
               "Class rule: anticoagulant + antiplatelet"))
    elif _either(ta, tb, {"anticoagulant"}, {"nsaid"}):
        add(_f(pair, "major", "Bleeding",
               "NSAIDs impair platelets and injure the stomach lining, on top of anticoagulation.",
               "Higher risk of GI and other major bleeding.",
               "Avoid; prefer paracetamol (acetaminophen) for pain. If unavoidable, shortest course plus a PPI.",
               "Class rule: anticoagulant + NSAID"))
    elif _either(ta, tb, {"antiplatelet"}, {"nsaid"}):
        add(_f(pair, "moderate", "Bleeding",
               "Additive effect on platelets and the stomach lining; ibuprofen can also block low-dose aspirin's "
               "antiplatelet effect.",
               "Higher risk of GI bleeding.",
               "Avoid regular NSAID use if possible; consider a PPI. With low-dose aspirin, take aspirin first.",
               "Class rule: antiplatelet + NSAID"))
    elif "antiplatelet" in ta and "antiplatelet" in tb:
        add(_f(pair, "moderate", "Bleeding (two antiplatelets)",
               "Two antiplatelet drugs (additive).",
               "Higher bleeding risk.",
               "Often intended (dual antiplatelet therapy after a stent or ACS): confirm the indication and planned "
               "duration.",
               "Class rule: dual antiplatelet therapy"))
    if _either(ta, tb, {"anticoagulant", "antiplatelet", "nsaid"}, {"ssri", "snri"}):
        add(_f(pair, "moderate", "Bleeding",
               "SSRIs/SNRIs deplete platelet serotonin, which weakens clotting, on top of the other drug.",
               "Higher risk of bleeding, especially GI.",
               "Watch for bleeding; consider a PPI, especially in older adults or with a history of GI bleeding.",
               "Class rule: SSRI/SNRI + drug affecting haemostasis"))

    # CNS / respiratory depression
    if _either(ta, tb, {"opioid"}, {"benzo"}):
        add(_f(pair, "major", "Profound sedation and respiratory depression",
               "Additive CNS and respiratory depression.",
               "Profound sedation, respiratory depression, coma and death.",
               "Avoid unless there is no alternative; lowest doses for the shortest time; monitor breathing and "
               "sedation; consider naloxone.",
               "Class rule: opioid + benzodiazepine (FDA boxed warning)"))
    elif _either(ta, tb, {"opioid"}, {"gabapentinoid"}):
        add(_f(pair, "major", "Respiratory depression",
               "Gabapentinoids add CNS and respiratory depression to the opioid.",
               "Sedation and respiratory depression, especially in older adults or with lung disease.",
               "Start the gabapentinoid low, monitor breathing and sedation; consider naloxone.",
               "Class rule: opioid + gabapentinoid (FDA warning, 2019)"))
    elif _either(ta, tb, {"opioid"}, _SEDATIVES - {"benzo", "gabapentinoid"}):
        add(_f(pair, "major", "Sedation and respiratory depression",
               "Additive CNS depression.",
               "Profound sedation, respiratory depression, coma and death.",
               "Avoid unless there is no alternative; lowest doses; monitor breathing and sedation.",
               "Class rule: opioid + other CNS depressant (opioid boxed warning)"))
    elif "opioid" in ta and "opioid" in tb:
        add(_f(pair, "moderate", "Duplicate opioids",
               "Two opioids (additive).",
               "Sedation, respiratory depression, overdose.",
               "Check that both are intended (e.g. long-acting plus breakthrough), and the total dose.",
               "Class rule: two opioids"))
    elif (ta & _SEDATIVES) and (tb & _SEDATIVES):
        add(_f(pair, "moderate", "Additive sedation",
               "Both drugs depress the CNS.",
               "Drowsiness, impaired driving, confusion and falls, especially in older adults.",
               "Use the lowest doses; warn about driving and alcohol; review the need for both.",
               "Class rule: two CNS depressants"))

    # Potassium, RAAS, kidneys
    if _either(ta, tb, {"raas"}, {"k_sparing", "potassium"}):
        add(_f(pair, "major", "Hyperkalemia",
               "Both drugs raise serum potassium.",
               "Hyperkalemia, which can cause dangerous arrhythmias; higher risk with kidney disease or diabetes.",
               "Check potassium and creatinine before and within about a week of starting, then regularly; avoid "
               "potassium supplements unless potassium is low.",
               "Class rule: RAAS blocker + potassium-sparing diuretic or potassium"))
    elif _either(ta, tb, {"k_sparing"}, {"potassium"}):
        add(_f(pair, "major", "Hyperkalemia",
               "A potassium-sparing diuretic keeps potassium in while a supplement adds more.",
               "Hyperkalemia.",
               "Avoid unless potassium is low and closely monitored.",
               "Class rule: potassium-sparing diuretic + potassium"))
    elif _either(ta, tb, {"raas", "k_sparing", "potassium"}, {"k_raising_other"}):
        add(_f(pair, "moderate", "Hyperkalemia",
               "Both drugs can raise serum potassium.",
               "Hyperkalemia.",
               "Monitor potassium, especially with kidney impairment.",
               "Class rule: two potassium-raising drugs"))
    if (_either(ta, tb, {"ace"}, {"arb"}) or _either(ta, tb, {"ace", "arb"}, {"aliskiren"})):
        add(_f(pair, "major", "Dual RAAS blockade",
               "Two drugs blocking the renin-angiotensin system.",
               "Hyperkalemia, hypotension and acute kidney injury, with no added benefit in most patients.",
               "Avoid (aliskiren with an ACE inhibitor or ARB is contraindicated in diabetes).",
               "Class rule: dual renin-angiotensin system blockade"))
    elif _either(ta, tb, {"ace", "arb"}, {"nsaid"}):
        add(_f(pair, "moderate", "Kidney function and blood pressure",
               "NSAIDs reduce kidney blood flow and sodium excretion, opposing the ACE inhibitor/ARB.",
               "Weaker blood pressure control; acute kidney injury, especially if dehydrated or with a diuretic.",
               "Prefer short courses; keep hydrated; check creatinine and blood pressure.",
               "Class rule: ACE inhibitor/ARB + NSAID"))

    # Lithium
    if _either(ta, tb, {"lithium"}, {"thiazide", "ace", "arb", "nsaid"}):
        add(_f(pair, "major", "Lithium toxicity",
               "The other drug reduces lithium excretion by the kidneys.",
               "Lithium levels rise: tremor, confusion, ataxia, kidney damage.",
               "Avoid if possible; otherwise check the lithium level about 5-7 days after starting or changing the "
               "dose, and watch for toxicity.",
               "Class rule: lithium + drug reducing its clearance"))
    elif _either(ta, tb, {"lithium"}, {"loop"}):
        add(_f(pair, "moderate", "Lithium levels",
               "Loop diuretics can reduce lithium clearance (less than thiazides).",
               "Lithium levels may rise.",
               "Monitor the lithium level.",
               "Class rule: lithium + loop diuretic"))

    # Methotrexate
    if _either(ta, tb, {"methotrexate"}, {"trimethoprim"}):
        add(_f(pair, "major", "Methotrexate toxicity",
               "Both are folate antagonists, and trimethoprim reduces methotrexate excretion.",
               "Bone marrow suppression (pancytopenia).",
               "Avoid; if unavoidable, monitor blood counts closely.",
               "Class rule: methotrexate + trimethoprim"))
    elif _either(ta, tb, {"methotrexate"}, {"nsaid", "ppi"}):
        add(_f(pair, "moderate", "Methotrexate levels",
               "Reduced kidney clearance of methotrexate.",
               "Methotrexate toxicity, mostly with high (cancer) doses.",
               "With high-dose methotrexate avoid; with low weekly doses monitor blood counts and kidney function.",
               "Class rule: methotrexate + NSAID/PPI"))

    # Heart rate
    if _either(ta, tb, {"beta_blocker"}, {"nondhp_ccb"}):
        add(_f(pair, "major", "Bradycardia and heart block",
               "Both slow the heart rate and AV conduction and reduce contractility.",
               "Severe bradycardia, AV block, hypotension, heart failure.",
               "Avoid, especially IV verapamil; if used, monitor heart rate, ECG and blood pressure.",
               "Class rule: beta-blocker + verapamil/diltiazem"))
    elif _either(ta, tb, {"beta_blocker", "nondhp_ccb"}, {"brady_other"}) or (
        "brady_other" in ta and "brady_other" in tb
    ):
        add(_f(pair, "moderate", "Bradycardia",
               "Additive slowing of the heart rate and AV conduction.",
               "Bradycardia, AV block.",
               "Monitor heart rate and ECG.",
               "Class rule: two drugs that slow the heart"))

    # Glucose
    if _either(ta, tb, {"hypoglycemic"}, {"fq"}):
        add(_f(pair, "moderate", "Blood sugar swings",
               "Fluoroquinolones disturb glucose regulation.",
               "Severe hypoglycemia (including coma) or hyperglycemia.",
               "Monitor blood glucose closely during the course; consider another antibiotic.",
               "Class rule: glucose-lowering drug + fluoroquinolone (FDA warning, 2018)"))
    if _either(ta, tb, {"hypoglycemic"}, {"beta_blocker"}):
        add(_f(pair, "moderate", "Masked hypoglycemia",
               "Beta-blockers blunt the warning signs of hypoglycemia (tremor, palpitations); non-selective ones may "
               "also delay recovery.",
               "Hypoglycemia noticed late.",
               "Prefer a cardioselective beta-blocker; teach that sweating may be the only warning sign; monitor "
               "glucose.",
               "Class rule: glucose-lowering drug + beta-blocker"))
    hyp_a, hyp_b = ta & {"insulin", "sulfonylurea", "meglitinide"}, tb & {"insulin", "sulfonylurea", "meglitinide"}
    if hyp_a and hyp_b:
        add(_f(pair, "moderate", "Hypoglycemia",
               "Two drugs that lower glucose independently of glucose levels (additive).",
               "Hypoglycemia.",
               "Often intended; lower doses and monitor glucose. A sulfonylurea with a meglitinide is a "
               "duplication.",
               "Class rule: two insulin/insulin-secretagogue drugs"))

    # QT
    if "qt_known" in ta and "qt_known" in tb:
        add(_f(pair, "major", "QT prolongation",
               "Both drugs prolong the QT interval and have a known risk of torsades de pointes.",
               "Torsades de pointes, sudden cardiac death.",
               "Avoid if possible; otherwise baseline and follow-up ECG, correct potassium and magnesium.",
               "Class rule: two drugs with known torsades risk (CredibleMeds 'Known Risk' list)"))
    elif _either(ta, tb, {"qt_known"}, {"qt"}):
        add(_f(pair, "moderate", "QT prolongation",
               "Additive QT prolongation (one with known torsades risk, the other's label warns of QT effects).",
               "QT prolongation, torsades de pointes.",
               "Use with caution: ECG monitoring, correct potassium and magnesium, avoid in long QT.",
               "Class rule: known-risk QT drug + QT-prolonging drug"))

    # Specific combinations
    if _either(ta, tb, {"pde5"}, {"nitrate", "riociguat"}):
        add(_f(pair, "contraindicated", "Severe hypotension",
               "Both increase cGMP and dilate blood vessels.",
               "Severe, possibly fatal hypotension.",
               "Do not combine (nitrates: wait at least 24 h after sildenafil/vardenafil, 48 h after tadalafil).",
               "Class rule: PDE5 inhibitor + nitrate/riociguat"))
    if _either(ta, tb, {"clopidogrel"}, {"omeprazole_like"}):
        add(_f(pair, "major", "Reduced clopidogrel effect",
               "Omeprazole/esomeprazole inhibit CYP2C19, which turns clopidogrel into its active form.",
               "Less antiplatelet effect: higher risk of stent thrombosis and heart attack.",
               "Avoid; use pantoprazole if a PPI is needed.",
               "Class rule: clopidogrel + omeprazole/esomeprazole (clopidogrel label)"))
    if _either(ta, tb, {"allopurinol"}, {"thiopurine"}):
        add(_f(pair, "major", "Thiopurine toxicity",
               "Allopurinol blocks xanthine oxidase, which breaks down azathioprine/mercaptopurine.",
               "Severe bone marrow suppression.",
               "Avoid, or reduce the azathioprine/mercaptopurine dose to a quarter and monitor blood counts.",
               "Class rule: allopurinol + azathioprine/mercaptopurine"))
    if _either(ta, tb, {"fq", "tetracycline", "levothyroxine"}, {"cation"}):
        add(_f(pair, "moderate", "Reduced absorption",
               "Calcium, iron, magnesium, aluminium or zinc bind the drug in the gut.",
               "Much lower absorption: treatment failure.",
               "Separate the doses: take the antibiotic 2 h before or 6 h after; levothyroxine 4 h apart.",
               "Class rule: chelation with polyvalent cations"))

    # Same ingredient, then same class
    shared = set(rules.ingredients(a)) & set(rules.ingredients(b))
    if shared:
        add(_f(pair, "major", "Same ingredient twice",
               f"Both products contain {', '.join(sorted(shared))}.",
               "Accidental double dosing (e.g. paracetamol/acetaminophen in two products: liver damage).",
               "Check whether both are intended; count the total daily dose.",
               "Class rule: duplicate ingredient"))
    else:
        covered = {"opioid", "anticoagulant", "antiplatelet"}
        dup = next((t for t in _DUPLICATE_TAGS if t in ta and t in tb and t not in covered), None)
        if dup:
            add(_f(pair, "moderate", "Duplicate therapy",
                   f"Both are {LABELS.get(dup, dup)}.",
                   "More side effects without more benefit.",
                   "Usually a duplication: check that both are intended.",
                   "Class rule: two drugs of the same class"))
        elif not out:
            same_atc = sorted(_atc_classes(a) & _atc_classes(b))
            if same_atc:
                add(_f(pair, "moderate", "Duplicate therapy",
                       f"Same therapeutic class: {same_atc[0]} (WHO ATC).",
                       "More side effects without more benefit.",
                       "Check that both are intended.",
                       "Class rule: same ATC class (RxClass)"))
    return out


def pd_findings(drugs: list[dict]) -> list[dict]:
    out = []
    for i, a in enumerate(drugs):
        for b in drugs[i + 1:]:
            out += _pair_rules(a, b)

    # Triple whammy: RAAS blocker + diuretic + NSAID.
    raas = [d for d in drugs if tags(d) & {"ace", "arb", "aliskiren"}]
    diur = [d for d in drugs if "diuretic" in tags(d)]
    nsaid = [d for d in drugs if "nsaid" in tags(d)]
    if raas and diur and nsaid:
        group = list(dict.fromkeys(id(d) for d in raas[:1] + diur[:1] + nsaid[:1]))
        members = [d for d in drugs if id(d) in group]
        if len(members) == 3:
            out.append(_f(members, "major", "\"Triple whammy\": acute kidney injury",
                          "ACE inhibitor/ARB + diuretic + NSAID together cut kidney blood flow from three sides.",
                          "Acute kidney injury, especially in older adults or when dehydrated.",
                          "Avoid the NSAID; if unavoidable, short course with creatinine and fluid monitoring; pause "
                          "during dehydrating illness.",
                          "Class rule: triple whammy (RAAS blocker + diuretic + NSAID)"))

    # Anticholinergic burden.
    scored = [(d, acb_score(d)) for d in drugs]
    scored = [(d, s) for d, s in scored if s]
    total = sum(s for _, s in scored)
    if len(scored) >= 2 and total >= 3 and any(s >= 2 for _, s in scored):
        out.append(_f([d for d, _ in scored], "moderate", f"High anticholinergic burden (ACB score {total})",
                      "Each drug blocks acetylcholine; the effects add up. "
                      + ", ".join(f"{d['name']} {s}" for d, s in scored) + ".",
                      "Confusion, delirium, falls, constipation, urinary retention; linked to dementia in older adults.",
                      "Review whether each is needed; prefer less anticholinergic alternatives, especially in older "
                      "adults.",
                      "Class rule: Anticholinergic Cognitive Burden scale (total 3 or more)"))
    return out


# ---------------------------------------------------------------------
# 2. Class-aware label matching
# ---------------------------------------------------------------------

_PHRASES = {
    "nsaid": r"\bNSAIDs?\b|non-?steroidal anti-?inflammatory",
    "anticoagulant": r"\banti-?coagula(nts?|tion)\b",
    "antiplatelet": r"anti-?platelet|platelet (aggregation )?inhibitors?|\bP2Y12",
    "serotonergic": r"serotonergic",
    "ssri": r"\bSSRIs?\b|selective serotonin re-?uptake inhibitors?",
    "snri": r"\bSNRIs?\b|serotonin(?: and |-)norepinephrine re-?uptake inhibitors?",
    "tca": r"tricyclic antidepressants?|\bTCAs?\b",
    "maoi": r"\bMAOIs?\b|mono-?amine oxidase inhibitors?|\bMAO inhibitors?",
    "cns_depressant": r"\bCNS depressants?|central nervous system (\(CNS\) )?depressants?",
    "opioid": r"\bopioids?\b(?! antagonists?)",
    "benzo": r"benzodiazepines?",
    "raas": r"renin-angiotensin|\bRAAS\b|\bRAS (blockers?|inhibitors?)",
    "ace": r"\bACE inhibitors?|angiotensin[- ]converting[- ]enzyme (\(ACE\) )?inhibitors?",
    "arb": r"angiotensin (II )?receptor (blockers?|antagonists?)|\bARBs?\b",
    "k_sparing": r"potassium[- ]sparing diuretics?|aldosterone antagonists?",
    "potassium": r"potassium supplements?|potassium-containing|potassium salts?",
    "diuretic": r"\bdiuretics?\b",
    "anticholinergic": r"anticholinergic",
    "hypoglycemic": r"\binsulin\b|insulin secretagogues?|sulfonylureas?|antidiabetic|hypoglycemic agents?",
    "beta_blocker": r"beta[- ]?(adrenergic )?(receptor )?blockers?|beta[- ]blocking",
    "fq": r"fluoroquinolones?|\bquinolones?",
    "triptan": r"\btriptans?\b|5-?HT1[BD/]* (receptor )?agonists?",
    "statin": r"\bstatins?\b|HMG-?CoA reductase inhibitors?",
    "ppi": r"proton pump inhibitors?|\bPPIs?\b",
    "antipsychotic": r"antipsychotics?|neuroleptics?",
    "tetracycline": r"\btetracyclines\b",
    "cation": r"polyvalent cations?|antacids?|(calcium|iron|magnesium|aluminum|aluminium|zinc)[- ](containing|supplements?|salts?)",
}
_PHRASE_RES = {tag: re.compile(p, re.I) for tag, p in _PHRASES.items()}

_CYP_RE = re.compile(
    r"((?:(?:strong|moderate|weak|potent)\s*(?:,|or|and|/|and/or|to)?\s*)*)"
    r"(?:CYP\s?|cytochrome P450\s?)(\d[A-Z]\d{0,2})(?:/\d?[A-Z]?\d{0,2})?\s+(inhibitors?|inducers?)",
    re.I,
)
_PGP_RE = re.compile(r"\bP-?gp inhibitors?|P-glycoprotein (\(P-gp\) )?inhibitors?", re.I)

_CONTRA_RE = re.compile(r"contraindicat|\bdo not (co-?administer|use|take|give|combine)|must not be", re.I)
_NOT_CONTRA_RE = re.compile(r"\bnot (been )?contraindicated|no contraindication", re.I)
_MAJOR_RE = re.compile(r"\bavoid|not recommended|life-threatening|fatal|death|serious|severe", re.I)
_MINOR_RE = re.compile(r"not clinically (significant|relevant|meaningful)|no (dose|dosage) adjustment|no clinically", re.I)
_MODERATE_RE = re.compile(
    r"monitor|do not exceed|reduc\w* (the )?dos|dose (reduction|adjustment)|adjust|caution|consider|"
    r"may (increase|decrease|enhance|reduce|potentiate)|increase\w* (the )?(risk|exposure|concentration|level)",
    re.I,
)


def wording_severity(sentence: str) -> str:
    if _CONTRA_RE.search(sentence):
        return "contraindicated"
    if _MAJOR_RE.search(sentence):
        return "major"
    if _MINOR_RE.search(sentence):
        return "minor"
    if _MODERATE_RE.search(sentence):
        return "moderate"
    return "possible"


def _split(section: str, text: str) -> list[tuple[str, str, str]]:
    """(section, sentence, quote): the quote adds the next sentence, which often holds the advice."""
    parts = [" ".join(x.split()) for x in re.split(r"(?<=[.;])\s+", text)]
    out = []
    for i, x in enumerate(parts):
        if len(x) > 15:
            nxt = parts[i + 1] if i + 1 < len(parts) else ""
            out.append((section, x, f"{x} {nxt}".strip() if nxt and len(x) + len(nxt) < 380 else x))
    return out


def _sentences(drug: dict) -> list[tuple[str, str, str]]:
    """(section, sentence, quote) from the label's interaction-relevant text, tables included line by line."""
    s = drug.get("sections") or {}
    out = []
    for label in ("Contraindications", "Drug Interactions"):
        data = s.get(label) or {}
        for bullet in data.get("bullets") or []:
            out += _split(label, bullet)
        for table in data.get("tables") or []:
            out += [(label, " ".join(x.split()), " ".join(x.split())) for x in table.splitlines() if len(x.strip()) > 15]
    for label, text in (s.get("_interaction_extra") or {}).items():
        out += _split(label, text)
    return out


_LEVELS = {"weak": 1, "moderate": 2, "strong": 3, "potent": 3}


def _window(text: str, pos: int, before: int = 140, after: int = 240) -> str:
    """The part of a long label passage around a match, cut at word boundaries."""
    if len(text) <= before + after:
        return text
    start, end = max(0, pos - before), min(len(text), pos + after)
    if start:
        start = text.find(" ", start) + 1 or start
    if end < len(text):
        end = text.rfind(" ", start, end) if text.rfind(" ", start, end) > start else end
    return ("…" if start else "") + text[start:end].strip() + ("…" if end < len(text) else "")


def _cyp_match(sentence: str, other: dict) -> tuple[str, int] | None:
    """'a strong CYP3A inhibitor' when the sentence names a CYP/P-gp class the other drug is in (FDA table)."""
    roles = rules._roles(other)
    for m in _CYP_RE.finditer(sentence):
        words = [w.lower() for w in re.findall(r"strong|moderate|weak|potent", m.group(1) or "", re.I)]
        enzyme = m.group(2).upper()
        enzyme = "3A" if enzyme.startswith("3A") else enzyme
        kind = "inhibits" if m.group(3).lower().startswith("inhibitor") else "induces"
        level = roles[kind].get(enzyme)
        if not level:
            continue
        if words and _LEVELS.get(level, 0) < min(_LEVELS[w] for w in words):
            continue
        return f"a {level} CYP{enzyme} {'inhibitor' if kind == 'inhibits' else 'inducer'} (FDA CYP table)", m.start()
    pm = _PGP_RE.search(sentence)
    if pm and "P-gp" in roles["transporter_inhibits"]:
        return "a P-gp inhibitor (FDA table)", pm.start()
    return None


def label_class_findings(drugs: list[dict]) -> list[dict]:
    """A's label sentence names B (or a class B is in): quoted, with the severity its wording suggests."""
    best: dict[tuple, dict] = {}
    for a in drugs:
        sentences = _sentences(a)
        if not sentences:
            continue
        for b in drugs:
            if b is a:
                continue
            b_names = [n for n in rules.ingredients(b) if n not in rules.ingredients(a)]
            b_tags = tags(b)
            for section, sentence, quote in sentences:
                low = sentence.lower()
                why, pos, exact = None, 0, True
                named = next((n for n in b_names if rules._has_word(low, n)), None)
                if named:
                    why = f"names {named}"
                    pos = re.search(r"(?<![a-z0-9])" + re.escape(named), low).start()
                else:
                    cyp = _cyp_match(sentence, b)
                    if cyp:
                        why, pos = f"names a class {b['name']} is in: {cyp[0]}", cyp[1]
                    else:
                        for t, rx in _PHRASE_RES.items():
                            m = rx.search(sentence) if t in b_tags else None
                            if m:
                                why, pos = f"names a class {b['name']} is in: {LABELS.get(t, t)}", m.start()
                                exact = False  # a class word can sit in a sentence about another drug
                                break
                if not why:
                    continue
                if len(sentence) > 380:  # one long unsplit passage: judge and quote the part around the match
                    sentence = quote = _window(sentence, pos)
                sev = wording_severity(sentence)
                if section == "Contraindications" and exact and RANK[sev] < RANK["major"]:
                    sev = "contraindicated"
                # A label that names this drug (or its CYP class) as contraindicated sets a minimum.
                firm = exact and sev == "contraindicated" and not _NOT_CONTRA_RE.search(sentence)
                key = (a["name"], b["name"])
                prev = best.get(key)
                if prev is None or RANK[sev] > RANK[prev["severity"]]:
                    best[key] = {
                        "drugs": [a["name"], b["name"]], "severity": sev, "title": "Label statement",
                        "mechanism": "", "effect": "", "management": "",
                        "source": f"{a['name']} label, {section}", "why": why,
                        "quote": quote[:400], "floor": firm,
                    }
    return list(best.values())
