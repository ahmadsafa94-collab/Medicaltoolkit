"""
The drug interaction checker.

Everything shown comes from a fixed database built from FDA prescribing-label
text (interaction_data/checker_db.json.gz): which ingredient each statement
belongs to, which other ingredients it names, and which class or mechanism
groups it speaks of ("CYP3A4 strong inhibitor", "QT-prolonging"). A pair is
flagged when one drug's text names the other drug, or a group the other drug
belongs to. No AI call and no network call: the same drugs always give the
same cards.

The matching and the wording of the cards follow the reference checker this
was built from, statement for statement -- change them with care.

Database layout:
  ING     ingredient names                    IG   per ingredient: group ids
  GROUPS  group names                         SRC  source strings
  E       [display name, [ingredient ids], "brand; brand", [extra group ids]]
  S       [owner ingredient ids, src id, section, severity 0-4, text,
           named ingredient ids, group ids, group severity or None]
  ETH / GFJ / LAB   the ingredient ids standing for alcohol, grapefruit, lab tests
  PREG / LACT       [ingredient ids, text, src id]
"""

import gzip
import json
import logging
import os
import re
import threading

logger = logging.getLogger(__name__)

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "interaction_data", "checker_db.json.gz")

SEVERITY_NAMES = ["Contraindicated", "Major", "Moderate", "Minor", "No interaction expected"]
# The keys the rest of the app uses for the same grades.
SEVERITY_KEYS = {0: "contraindicated", 1: "major", 2: "moderate", 3: "minor", 4: "none", 5: "info", 6: "not_found"}
SEVERITY_LABELS = {
    "contraindicated": "Contraindicated", "major": "Major", "moderate": "Moderate", "minor": "Minor",
    "none": "No interaction expected", "info": "Information", "not_found": "No interaction found",
}
SEVERITY_EMOJI = {
    "contraindicated": "🔴", "major": "🟠", "moderate": "🟡", "minor": "🟢", "none": "⚪", "info": "ℹ️", "not_found": "⚪",
}
NOTE = (
    "Each result is assembled from FDA prescribing-label text (Drug Interactions, Contraindications, Boxed Warning, "
    "Warnings/Precautions and Lab Test sections) and drug reference safety sections. A pair is flagged when one "
    "drug's text names the other drug, its class, or a mechanism group it belongs to. Severity is graded from the "
    "label wording. \"No interaction found\" means none of these texts mention it; it is not proof of safety."
)
NOT_FOUND_TEXT = "No interaction found in the label or reference texts."
NOT_FOUND_DETAIL = (
    "None of the FDA label sections or reference monographs for either drug mention the other drug, its class, or a "
    "shared mechanism group. This does not prove the combination is safe."
)

_lock = threading.Lock()
_D = None


class _Db:
    def __init__(self, raw: dict):
        self.ING = raw["ING"]
        self.IG = raw["IG"]
        self.GR = raw["GROUPS"]
        self.SRC = raw["SRC"]
        self.E = raw["E"]
        self.S = raw["S"]
        self.ETH, self.GFJ, self.LAB = raw["ETH"], raw["GFJ"], raw["LAB"]
        self.PREG, self.LACT = raw["PREG"], raw["LACT"]
        self.by_owner = {}
        for i, s in enumerate(self.S):
            for o in s[0]:
                self.by_owner.setdefault(o, []).append(i)
        self.lc = [e[0].lower() for e in self.E]
        self.al = [(e[2] or "").lower() for e in self.E]
        # Exact-name lookups: display name, each brand, and a lone ingredient's name.
        self.exact = {}
        for i, e in enumerate(self.E):
            self.exact.setdefault(self.lc[i], i)
        for i, e in enumerate(self.E):
            if len(e[1]) == 1:
                self.exact.setdefault(self.ING[e[1][0]].lower(), i)
        for i, e in enumerate(self.E):
            for alias in (e[2] or "").split("; "):
                if alias.strip():
                    self.exact.setdefault(alias.strip().lower(), i)
        # A combination typed as its parts ("amoxicillin and clavulanate") finds the product with exactly those.
        self.by_set = {}
        for i in sorted(range(len(self.E)), key=lambda i: len(self.E[i][0])):
            self.by_set.setdefault(frozenset(self.E[i][1]), i)


def _db() -> _Db:
    global _D
    if _D is None:
        with _lock:
            if _D is None:
                with gzip.open(_PATH, "rt", encoding="utf-8") as f:
                    _D = _Db(json.load(f))
                logger.info("Interaction database loaded: %d drugs, %d statements", len(_D.E), len(_D.S))
    return _D


def warm() -> None:
    """Loads the database ahead of the first check (a few seconds). Never raises."""
    try:
        _db()
    except Exception:
        logger.exception("Interaction database failed to load")


# ---------------------------------------------------------------------------
# Regular expressions, written as in the reference checker (JavaScript rules:
# \w and \b are ASCII, \s also takes the Unicode spaces).
# ---------------------------------------------------------------------------

_WS = "\\s\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000\\ufeff"


def _js(pattern: str, flags: str = ""):
    out, i, in_class = [], 0, False
    while i < len(pattern):
        c = pattern[i]
        if c == "\\" and i + 1 < len(pattern):
            nxt = pattern[i + 1]
            out.append((_WS if in_class else "[" + _WS + "]") if nxt == "s" else c + nxt)
            i += 2
            continue
        if c == "[" and not in_class:
            in_class = True
        elif c == "]" and in_class:
            in_class = False
        out.append(c)
        i += 1
    return re.compile("".join(out), re.ASCII | (re.IGNORECASE if "i" in flags else 0))


_EFF = [(_js(p, "i"), n) for p, n in [
    (r"serotonin syndrome", "serotonin syndrome"),
    (r"QTc?\b|torsade|ventricular arrhythmi", "QT interval prolongation"),
    (r"bleed|hemorrhag", "increased risk of bleeding"),
    (r"respiratory depression", "respiratory depression"),
    (r"CNS depression|profound sedation|sedation|somnolence", "CNS depression"),
    (r"hypertensive (?:crisis|reaction)", "hypertensive crisis"),
    (r"hypotension", "hypotension"),
    (r"hyperkalemia", "hyperkalemia"),
    (r"hypoglycemi", "hypoglycemia"),
    (r"myopathy|rhabdomyolysis", "myopathy or rhabdomyolysis"),
    (r"lactic acidosis", "lactic acidosis"),
    (r"nephrotox|renal (?:failure|impairment|toxicity)|acute kidney|decrease in renal function", "nephrotoxicity"),
    (r"hepatotox|liver injury", "hepatotoxicity"),
    (r"seizure", "seizures"),
    (r"myelosuppression|neutropenia|agranulocytosis|bone marrow", "myelosuppression"),
    (r"digoxin (?:toxicity|concentration)|serum digoxin", "digoxin toxicity"),
    (r"lithium (?:toxicity|concentration)|serum lithium", "lithium toxicity"),
    (r"(?:reduced|decreased|loss of|diminished) (?:\w+ ){0,2}(?:efficacy|effectiveness|antiplatelet|contraceptive|therapeutic)",
     "reduced therapeutic effect"),
    (r"bradycardia|heart block|AV block", "bradycardia"),
    (r"hyponatremia", "hyponatremia"),
    (r"impair\w* (?:\w+ ){0,3}(?:mental|motor|judgment|thinking|psychomotor)|alertness|operating (?:hazardous )?machinery",
     "impairment of mental and motor skills"),
    (r"disulfiram[- ]like|flushing", "disulfiram-like reaction"),
    (r"dose[- ]dumping|rapid release", "dose dumping (rapid drug release)"),
]]

_MG = [
    (_js(r"^CYP(\w+) (?:strong |moderate )?inhibitor$"), "inh"),
    (_js(r"^CYP(\w+) (?:strong |moderate )?inducer$"), "ind"),
    (_js(r"^CYP(\w+) substrate$"), "sub"),
    (_js(r"^P-gp inhibitor$"), "pinh"),
    (_js(r"^P-gp substrate$"), "psub"),
]
_MGMT = _js(
    r"\bavoid|contraindicat|do not|must not|reduce|decrease the dos|increase the dos|adjust|monitor|consider|\bstop\b|"
    r"withhold|limit|reserve|separate|hours (?:before|after)|titrat|inform patients|caution|discontinu|not recommended|"
    r"should not|initiate .* (?:at|with) (?:a )?(?:lower|reduced)|lower (?:starting )?dose", "i")

_INDUC = _js(r"induc", "i")
_INHIBIT = _js(r"inhibit", "i")
_G_SERO = _js(r"serotonergic|SSRI|SNRI|MAOI|triptan|tricyclic")
_G_CNS = _js(r"CNS depressant|benzodiazepine|opioid|barbiturate|sedative|antipsychotic|muscle relaxant")
_G_HEMO = _js(r"anticoagulant|antiplatelet|NSAID|salicylate")
_G_K = _js(r"potassium|ACE inhibitor|ARB")
_G_BP = _js(r"antihypertensive|alpha blocker|nitrate|PDE-5|calcium channel")
_G_CATION = _js(r"polyvalent cation")
_T_CYP = _js(r"CYP\s?(\d[A-Z]\d{0,2})", "i")
_T_PGP = _js(r"P-gp|P-glycoprotein", "i")
_T_XO = _js(r"xanthine oxidase|XO inhibitor", "i")
_T_RENAL = _js(r"renal (?:clearance|elimination|tubular|excretion)|tubular secretion", "i")
_T_PROTEIN = _js(r"protein[- ]binding|protein[- ]bound|displace", "i")
_T_ABSORB = _js(r"absorption|chelat|\bbind", "i")
_T_QT = _js(r"QTc?\b")
_T_SERO = _js(r"serotonin", "i")
_T_CNS = _js(r"CNS|sedation|respiratory depression", "i")
_T_BLEED = _js(r"bleed", "i")
_REL_GROUP = _js(r"inhibit|induc|substrate|metaboli|prolong|serotonerg|CNS|depress|bleed|hemosta|potassium|hypotens|"
                 r"absorption|contracept|class|drugs|agents", "i")
_ABBR = _js(r"\b(e\.g|i\.e|approx|vs)\.", "i")
_SENT_SPLIT = _js(r"(?<=[.;])\s+(?=[A-Z(•])")
_SETID = _js(r"\s*\[setid[^\]]*\]")
_SRC_FDA = _js(r"^FDA label: (.*?) \((.*?)\), revised (\d{4}-\d{2})")
_MC_NUM = _js(r"^\d+(?:\.\d+)+\s+")
_MC_START = _js(r"\b(?:Concomitant|Coadministration|Co-administration|The use|Use|Avoid|Do not|In patients|If|Monitor|"
                r"Administration|When|Patients)\b")
_MC_SPLIT = _js(r"\s\d+(?:\.\d+)+\s+(?=[A-Z])")
_MC_DOT = _js(r"\s+\.")
_MC_HEAD = _js(r"^[A-Z][\w\s,()\/-]{2,45}:\s+(?=[A-Z])")
_MC_KEEP = _js(r"Intervention|Management", "i")
_MC_LEAD = _js(r"^(?:Intervention|Clinical Management|Clinical Impact)\s*:\s*", "i")
_CAPWORD = _js(r"[A-Z][a-z]+")
_STRONG = _js(r"contraindicat|\bavoid|do not|must not|\bstop\b|withhold", "i")
_FORMS = _js(r"\b(?:tablets?|capsules?|extended[- ]release|delayed[- ]release|injection|oral (?:solution|suspension)|"
             r"for oral suspension|hydrochloride|sodium)\b")
_NOT_AZ = _js(r"[^a-z]")
_PK_INH = _js(r"inhibition of CYP|inhibition of P-gly")
_PK_IND = _js(r"induction")
_PK_VICTIM = _js(r"mediated (.+?) (?:metabolism|transport)")
_PI_VICTIM = _js(r"mediated (.+?) metabolism")
_UP1 = _js(r"(?:increas|elevat|rais)\w* (?:the )?(\w+) (?:exposure|(?:plasma |serum |blood )?concentrations?|levels?)", "i")
_UP2 = _js(r"(?:increas|elevat|rais)\w* (?:the )?(?:\w+ ){0,3}(?:exposure|(?:plasma |serum |blood )?concentrations?|"
           r"levels?|AUC) of (\w+)", "i")
_UP3 = _js(r"(\w+) (?:exposure|(?:plasma |serum )?concentrations?|levels?) (?:\w+ ){0,3}(?:increas|elevat)", "i")
_DN = _js(r"(?:decreas|reduc|lower)\w* (?:the )?(?:\w+ ){0,3}(?:exposure|(?:plasma |serum |blood )?concentrations?|"
          r"levels?|AUC|efficacy|effectiveness) (?:of )?(\w+)", "i")
_EXPOSURE = _js(r"^increased \S+ exposure|^decreased \S+ exposure")
_VIC = _js(r"^\w+ (\S+) exposure")
_CYP3A = _js(r"CYP3A-")
_MEDIATED_END = _js(r"-mediated metabolism$")
_PREG_CI = _js(r"contraindicated in pregnan|contraindicated (?:for use )?in (?:women|patients|females) who are pregnant|"
               r"contraindicated during pregnancy", "i")
_PREG_MAJOR = _js(r"(?:can|may|could) cause (?:\w+ ){0,2}fetal harm|embryo-?fetal (?:toxicity|death) (?:has|have) been|"
                  r"do not breastfeed|advise (?:women|patients|a woman) not to breastfeed|breastfeeding is not recommended|"
                  r"not recommended during breastfeeding|is contraindicated (?:in|during) breastfeeding", "i")
_RX_ESCAPE = re.compile(r"[.*+?^${}()|\[\]\\]")


# ---------------------------------------------------------------------------
# Finding a drug
# ---------------------------------------------------------------------------

def _entry(i: int) -> dict:
    D = _db()
    e = D.E[i]
    return {"id": i, "name": e[0], "ingredients": [D.ING[x] for x in e[1]], "brands": e[2] or ""}


def search(query: str, limit: int = 14) -> list[dict]:
    """Drugs whose name starts with, contains, or has a brand name containing the text. Best first."""
    v = (query or "").strip().lower()
    if len(v) < 2:
        return []
    D = _db()
    a, b, c = [], [], []
    for i in range(len(D.E)):
        if D.lc[i].startswith(v):
            a.append(i)
        elif v in D.lc[i]:
            b.append(i)
        elif v in D.al[i]:
            c.append(i)
        if len(a) > 25:
            break
    a.sort(key=lambda i: len(D.E[i][0]))
    out = []
    for i in (a + b + c)[:limit]:
        e = D.E[i]
        hint = ""
        if v not in D.lc[i]:
            m = next((x for x in e[2].split("; ") if v in x.lower()), None)
            hint = m or ""
        elif e[2]:
            hint = ", ".join(e[2].split("; ")[:3])
        item = _entry(i)
        item["hint"] = hint
        out.append(item)
    return out


_SALTS = {
    "hydrochloride", "hcl", "sodium", "potassium", "calcium", "magnesium", "succinate", "tartrate", "maleate", "fumarate",
    "mesylate", "besylate", "sulfate", "phosphate", "acetate", "citrate", "bromide", "chloride", "nitrate", "tosylate",
    "dihydrate", "monohydrate", "hydrobromide", "bitartrate", "malate", "pamoate", "disodium", "hemifumarate", "er", "xr",
    "sr", "xl", "cr", "la", "dr", "ec", "odt",
}
_PART_SPLIT = re.compile(r"\s*(?:/|\+|,|&|\band\b|\bwith\b)\s*")


def _lookup(D, v: str):
    i = D.exact.get(v)
    if i is None:
        # "metoprolol tartrate" for a drug listed under another salt or its base name.
        words = v.split(" ")
        while len(words) > 1 and words[-1] in _SALTS:
            words.pop()
            i = D.exact.get(" ".join(words))
            if i is not None:
                break
    return i


def resolve(name: str) -> dict | None:
    """The one drug a typed name stands for (its name, a brand, or its ingredients), or None."""
    v = re.sub(r"\s+", " ", (name or "").strip().lower())
    if not v:
        return None
    D = _db()
    i = _lookup(D, v)
    if i is None:
        parts = [x for x in _PART_SPLIT.split(v) if x]
        if len(parts) > 1:
            ids = set()
            for part in parts:
                k = _lookup(D, part)
                if k is None:
                    return None
                ids.update(D.E[k][1])
            i = D.by_set.get(frozenset(ids))
    return _entry(i) if i is not None else None


def resolve_any(*names) -> dict | None:
    """The first of the names that resolves."""
    for n in names:
        if isinstance(n, str) and n.strip():
            found = resolve(n)
            if found:
                return found
    return None


def entry_by_id(i) -> dict | None:
    try:
        i = int(i)
    except (TypeError, ValueError):
        return None
    return _entry(i) if 0 <= i < len(_db().E) else None


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

def _ing_name(e) -> str:
    D = _db()
    return " / ".join(D.ING[i] for i in e[1])


def _groups_of(e) -> set:
    D = _db()
    g = set(e[3] or [])
    for i in e[1]:
        g.update(D.IG[i])
    return g


def _hits_for(a, b) -> list[dict]:
    """Statements written for drug a that concern drug b."""
    D = _db()
    A, B, gb = set(a[1]), set(b[1]), _groups_of(b)
    seen, out = set(), []
    for o in a[1]:
        for si in D.by_owner.get(o, ()):
            if si in seen:
                continue
            seen.add(si)
            s = D.S[si]
            if not all(x in A for x in s[0]):
                continue
            if all(x in s[0] for x in B):
                continue
            if any(x in B for x in s[5]):
                out.append({"s": s, "sev": s[3], "basis": "named", "owner": a, "other": b, "g": []})
            else:
                g = [x for x in s[6] if x in gb]
                if g:
                    out.append({"s": s, "sev": 3 if s[7] is None else s[7], "basis": "group", "owner": a, "other": b, "g": g})
    return out


def _hits_special(a, special_id) -> list[dict]:
    D = _db()
    A, seen, out = set(a[1]), set(), []
    for o in a[1]:
        for si in D.by_owner.get(o, ()):
            if si in seen:
                continue
            seen.add(si)
            s = D.S[si]
            if all(x in A for x in s[0]) and special_id in s[5]:
                out.append({"s": s, "sev": s[3], "basis": "named", "owner": a, "g": []})
    return out


# ---------------------------------------------------------------------------
# Card text
# ---------------------------------------------------------------------------

def _mech_of(h) -> list[str]:
    D = _db()
    out = []
    text = h["s"][4]
    for gi in h["g"]:
        n = D.GR[gi]
        done = False
        for rx, kind in _MG:
            m = rx.search(n)
            if not m:
                continue
            if kind == "inh":
                out.append(f"inhibition of CYP{m.group(1)}-mediated {_ing_name(h['owner'])} metabolism")
            elif kind == "ind":
                out.append(f"induction of CYP{m.group(1)}-mediated {_ing_name(h['owner'])} metabolism")
            elif kind == "sub":
                way = "induction" if _INDUC.search(text) and not _INHIBIT.search(text) else "inhibition"
                out.append(f"{way} of CYP{m.group(1)}-mediated {_ing_name(h['other'])} metabolism")
            elif kind == "pinh":
                out.append(f"inhibition of P-glycoprotein-mediated {_ing_name(h['owner'])} transport")
            else:
                out.append(f"inhibition of P-glycoprotein-mediated {_ing_name(h['other'])} transport")
            done = True
            break
        if done:
            continue
        if n == "QT-prolonging":
            out.append("additive QT interval prolongation")
        elif _G_SERO.search(n):
            out.append("additive serotonergic effects")
        elif _G_CNS.search(n):
            out.append("additive CNS depression")
        elif _G_HEMO.search(n):
            out.append("additive effects on hemostasis")
        elif _G_K.search(n):
            out.append("additive hyperkalemic effects")
        elif _G_BP.search(n):
            out.append("additive hypotensive effects")
        elif _G_CATION.search(n):
            out.append("decreased absorption (binding/chelation)")
        else:
            out.append(f"class interaction ({n})")
    if not out:
        m = _T_CYP.search(text)
        if m:
            victim = None
            for n in (_ing_name(h["owner"]), _ing_name(h["other"])):
                first = n.split(" ")[0]
                try:
                    rx = _js("\\b" + first + "\\w* (?:is a |is an )?(?:\\w+ ){0,3}(?:substrate|metaboli[sz]ed)|"
                             "(?:exposure|concentrations?|levels?|metabolism) of " + first, "i")
                except re.error:
                    continue
                if rx.search(text):
                    victim = n
                    break
            way = "induction" if _INDUC.search(text) and not _INHIBIT.search(text) else "inhibition"
            out.append(f"{way} of CYP{m.group(1).upper()}-mediated {victim + ' ' if victim else ''}metabolism")
        elif _T_PGP.search(text):
            out.append("P-glycoprotein-mediated transport interaction")
        elif _T_XO.search(text):
            out.append("inhibition of xanthine oxidase-mediated metabolism")
        elif _T_RENAL.search(text):
            out.append("decreased renal clearance")
        elif _T_PROTEIN.search(text):
            out.append("displacement from protein binding")
        elif _T_ABSORB.search(text):
            out.append("altered absorption")
        elif _T_QT.search(text):
            out.append("additive QT interval prolongation")
        elif _T_SERO.search(text):
            out.append("additive serotonergic effects")
        elif _T_CNS.search(text):
            out.append("additive CNS depression")
        elif _T_BLEED.search(text):
            out.append("additive effects on hemostasis")
    return out


def _name_rx(e):
    D = _db()
    words = [_RX_ESCAPE.sub(lambda m: "\\" + m.group(0), D.ING[i]).replace(" ", "[\\s-]") for i in e[1] if len(D.ING[i]) > 3]
    if not words:
        return None
    try:
        return _js("\\b(?:" + "|".join(words) + ")", "i")
    except re.error:
        return None


def _sentences(text: str) -> list[str]:
    t = _ABBR.sub(lambda m: m.group(0).replace(".", "§", 1), text)
    return [x for x in (p.replace("§", ".").strip() for p in _SENT_SPLIT.split(t)) if x]


def _relevant(h) -> list[str]:
    ss = [x for x in _sentences(h["s"][4]) if len(x) <= 320]
    if h["basis"] == "named":
        r = _name_rx(h["other"])
        f = [x for x in ss if r.search(x)] if r else []
        if f:
            return f
    else:
        f = [x for x in ss if _REL_GROUP.search(x)]
        if f:
            return f[:3]
    return ss[:2]


def _src_short(i: int) -> str:
    s = _SETID.sub("", _db().SRC[i], count=1)
    m = _SRC_FDA.search(s)
    if m:
        name = m.group(1) if m.group(1).lower() == m.group(2).lower() else f"{m.group(1)} ({m.group(2)})"
        return f"{name} label, {m.group(3)}"
    return s


def _mg_clean(x: str) -> str:
    m = _MC_NUM.search(x)
    if m:
        x = x[m.end():]
        k = _MC_START.search(x[3:])
        if k:
            x = x[k.start() + 3:]
    x = _MC_DOT.sub(".", _MC_SPLIT.split(x)[0]).strip()
    m = _MC_HEAD.search(x)
    if m and not _MC_KEEP.search(m.group(0)):
        x = x[len(m.group(0)):]
    return _MC_LEAD.sub("", x, count=1)


def _dedupe(hs: list[dict]) -> list[dict]:
    seen, out = set(), []
    for h in hs:
        k = h["s"][4][:160].lower()
        if k in seen:
            continue
        seen.add(k)
        out.append(h)
    return out


def _unique(items) -> list:
    return list(dict.fromkeys(items))


def _mk_pair(a, b) -> dict | None:
    hs = _hits_for(a, b) + _hits_for(b, a)
    if not hs:
        return None
    hs = _dedupe(hs)
    real = [h for h in hs if h["sev"] < 4]
    sev = min(h["sev"] for h in real) if real else 4
    real.sort(key=lambda h: (h["sev"], 0 if h["basis"] == "named" else 1))
    top = [h for h in real if h["sev"] <= sev + 1][:8]
    mech = _unique(m for h in top for m in _mech_of(h))[:3]
    rel = " ".join(x for h in top for x in _relevant(h))
    effs = []
    pk = next((m for m in mech if _PK_INH.search(m)), None)
    pi = next((m for m in mech if _PK_IND.search(m)), None)
    if pk:
        v = _PK_VICTIM.search(pk)
        effs.append(f"increased {v.group(1) if v else ''} exposure".replace("  ", " ", 1))
    if pi:
        v = _PI_VICTIM.search(pi)
        effs.append(f"decreased {v.group(1) if v else ''} exposure".replace("  ", " ", 1))
    if not pk and not pi:
        names = [_ing_name(e).lower() for e in (a, b)]
        up = _UP1.search(rel) or _UP2.search(rel) or _UP3.search(rel)
        dn = _DN.search(rel)

        def who(m):
            if not m:
                return ""
            w = m.group(1).lower()
            hit = next((n for n in names if n.startswith(w) or w.startswith(n.split(" ")[0])), None)
            return hit + " " if hit else ""

        if up:
            effs.append(f"increased {who(up)}exposure")
        elif dn:
            effs.append(f"decreased {who(dn)}exposure or effect")
    for rx, n in _EFF:
        if rx.search(rel):
            effs.append(n)
    ef = _unique(effs)[:4]
    vic = _VIC.search(next((e for e in ef if _EXPOSURE.search(e)), ""))
    for i in range(len(mech)):
        mech[i] = _CYP3A.sub("CYP3A4-", mech[i], count=1)
        if vic and _MEDIATED_END.search(mech[i]):
            mech[i] = mech[i].replace("-mediated metabolism", f"-mediated {vic.group(1)} metabolism", 1)
    mech = _unique(mech)
    A, B = _ing_name(a).upper(), _ing_name(b).upper()
    if sev == 4:
        warn = f"No clinically significant interaction is expected between {A} and {B} according to the label text."
    else:
        if ef:
            what = ", ".join(ef[:-1]) + " and " + ef[-1] if len(ef) > 1 else ef[0]
        elif mech:
            what = "an interaction via " + mech[0]
        else:
            what = "an interaction (see clinical management)"
        warn = f"Concurrent use of {A} and {B} may result in {what}."

    cand, ra, rb = [], _name_rx(a), _name_rx(b)
    for hi, h in enumerate(real or hs):
        for x in _sentences(h["s"][4]):
            nx = _mg_clean(x)
            if not _MGMT.search(nx) or len(nx) < 25 or len(nx) > 300:
                continue
            if len(_CAPWORD.findall(nx)) > 18:
                continue
            score = (4 - h["sev"]) * 3 - hi * 0.05
            if (rb and rb.search(nx)) or (ra and ra.search(nx)):
                score += 3
            if _STRONG.search(nx):
                score += 2
            score -= len(nx) / 200
            cand.append((nx, score, _src_short(h["s"][1])))
    cand.sort(key=lambda c: -c[1])
    mg, keys = [], []
    for nx, _score, src in cand:
        k = _NOT_AZ.sub("", _FORMS.sub("", nx.lower()))
        if any(k[:50] in o or o[:50] in k for o in keys):
            continue
        keys.append(k)
        mg.append({"text": nx, "source": src})
        if len(mg) >= 4:
            break
    named = any(h["basis"] == "named" for h in real)
    both = len({id(h["owner"]) for h in real if h["basis"] == "named"}) > 1
    if sev == 4:
        evid = "Label states no significant interaction"
    elif both:
        evid = "Good: both drugs' texts name each other"
    elif named:
        evid = "Fair: named directly in one drug's text"
    else:
        evid = "Fair: class- or enzyme-level label statement that covers this drug"
    return {"type": "Drug", "title": f"{A} / {B}", "sev": sev, "warn": warn, "mech": mech, "mg": mg, "evid": evid,
            "hs": real or hs, "effects": ef}


def _mk_special(a, special_id, kind: str, label: str) -> dict | None:
    hs = _hits_special(a, special_id)
    if not hs:
        return None
    hs = _dedupe(hs)
    real = [h for h in hs if h["sev"] < 4]
    sev = min(h["sev"] for h in real) if real else 4
    real.sort(key=lambda h: h["sev"])
    top = [h for h in real if h["sev"] <= sev + 1]
    ef = _unique(n for h in top for rx, n in _EFF if rx.search(h["s"][4]))[:3]
    A = _ing_name(a).upper()
    if kind == "Lab":
        warn = f"{A} may interfere with laboratory test results{' (' + ', '.join(ef) + ')' if ef else ''}."
    else:
        warn = f"Concurrent use of {A} and {label} may result in {', '.join(ef) if ef else 'an interaction (see clinical management)'}."
    mg, keys = [], set()
    for h in real:
        for x in _sentences(h["s"][4]):
            if (kind != "Lab" and not _MGMT.search(x)) or len(x) < 25 or len(mg) >= 4:
                continue
            k = x.lower()[:70]
            if k in keys:
                continue
            keys.add(k)
            mg.append({"text": x, "source": _src_short(h["s"][1])})
    return {"type": kind, "title": f"{A} / {label.upper()}", "sev": sev, "warn": warn, "mech": [], "mg": mg,
            "evid": "Named in the drug's text", "hs": real or hs, "effects": ef}


def _mk_info(a, rows, kind: str) -> dict | None:
    A = set(a[1])
    best = None
    for r in rows:
        if all(x in A for x in r[0]) and (best is None or len(r[0]) > len(best[0])):
            best = r
    if best is None:
        return None
    t = best[1]
    sev = 0 if _PREG_CI.search(t) else 1 if _PREG_MAJOR.search(t) else 5
    return {"type": kind, "title": f"{_ing_name(a).upper()} / {kind.upper()}", "sev": sev, "warn": t, "mech": [], "mg": [],
            "evid": "FDA label summary", "hs": [], "info_source": _src_short(best[2]), "effects": []}


# ---------------------------------------------------------------------------
# The check
# ---------------------------------------------------------------------------

def _public_card(card: dict, drugs: list[str]) -> dict:
    D = _db()
    key = SEVERITY_KEYS[card["sev"]]
    hs = card["hs"]
    texts = []
    for h in hs[:25]:
        texts.append({
            "source": _src_short(h["s"][1]), "section": h["s"][2],
            "via": ", ".join(D.GR[x] for x in h["g"]) if h["basis"] == "group" else "",
            "severity": SEVERITY_NAMES[h["sev"]] if 0 <= h["sev"] < 5 else "",
            "text": h["s"][4],
        })
    effects = card.get("effects") or []
    title = ", ".join(effects[:2]) if effects else ""
    title = title[:1].upper() + title[1:] if title else ""
    out = {
        "type": card["type"], "drugs": drugs, "heading": card["title"], "severity": key,
        "severity_label": SEVERITY_LABELS[key], "title": title, "warning": card["warn"],
        "evidence": card["evid"], "mechanisms": card["mech"], "management_list": card["mg"],
        "source_texts": texts, "source_count": len(hs),
        "references": _unique(D.SRC[h["s"][1]] for h in hs),
        # The fields the older result shape had, so saved checks, the patient
        # lists and the chat text read a card the same way as before.
        "mechanism": "; ".join(card["mech"]), "effect": card["warn"],
        "management": " ".join(m["text"] for m in card["mg"]),
        "sources": _unique(t["source"] for t in texts)[:6],
        "quotes": [{"source": t["source"], "text": t["text"]} for t in texts[:2]],
    }
    if card.get("info_source"):
        out["info_source"] = card["info_source"]
        out["sources"] = [card["info_source"]]
    if card["sev"] == 6:
        out["detail"] = NOT_FOUND_DETAIL
    return out


def check(names_or_entries: list, extras: bool = True) -> dict:
    """
    names_or_entries: drug names (or the dicts search()/resolve() give) -- each must
    resolve; raises KeyError(name) for one that does not.
    Returns {"drugs", "cards", "interactions", "no_interaction", "counts", "bottom_line",
    "labels", "note", "markdown", "engine"}. "cards" holds everything, most severe first;
    "interactions" only the drug-drug cards that carry a real grade.
    """
    D = _db()
    chosen = []
    for item in names_or_entries:
        e = entry_by_id(item.get("id")) if isinstance(item, dict) and item.get("id") is not None else resolve(
            item.get("name") if isinstance(item, dict) else item)
        if e is None:
            raise KeyError(item.get("name") if isinstance(item, dict) else item)
        if isinstance(item, dict) and item.get("label"):
            e["name"] = item["label"]  # shown under the caller's own name for the drug
        if all(c["id"] != e["id"] for c in chosen):
            chosen.append(e)
    raw = [D.E[c["id"]] for c in chosen]
    cards = []
    for i in range(len(raw)):
        for j in range(i + 1, len(raw)):
            pair = [chosen[i]["name"], chosen[j]["name"]]
            c = _mk_pair(raw[i], raw[j])
            if c is None:
                c = {"type": "Drug", "title": f"{_ing_name(raw[i]).upper()} / {_ing_name(raw[j]).upper()}", "sev": 6,
                     "warn": NOT_FOUND_TEXT, "mech": [], "mg": [], "hs": [], "evid": "", "effects": []}
            cards.append((c["sev"], _public_card(c, pair)))
    if extras:
        for k, a in enumerate(raw):
            one = [chosen[k]["name"]]
            for special_id, kind, label in ((D.ETH, "Alcohol", "ethanol"), (D.GFJ, "Food", "grapefruit juice"), (D.LAB, "Lab", "lab")):
                c = _mk_special(a, special_id, kind, label)
                if c:
                    cards.append((c["sev"], _public_card(c, one)))
            for rows, kind in ((D.PREG, "Pregnancy"), (D.LACT, "Lactation")):
                c = _mk_info(a, rows, kind)
                if c:
                    cards.append((c["sev"], _public_card(c, one)))
    cards.sort(key=lambda c: c[0])
    cards = [c for _sev, c in cards]

    pairs = [c for c in cards if c["type"] == "Drug"]
    graded = [c for c in pairs if c["severity"] in ("contraindicated", "major", "moderate", "minor")]
    counts = {}
    for c in cards:
        if c["severity"] in ("contraindicated", "major", "moderate", "minor", "none"):
            counts[c["severity"]] = counts.get(c["severity"], 0) + 1
    if graded:
        parts = [f"{sum(1 for c in graded if c['severity'] == k)} {SEVERITY_LABELS[k].lower()}"
                 for k in ("contraindicated", "major", "moderate", "minor") if any(c["severity"] == k for c in graded)]
        bottom = f"{len(graded)} of {len(pairs)} drug pair{'s' if len(pairs) != 1 else ''} flagged ({', '.join(parts)}). " \
                 f"Most serious: {graded[0]['warning']}"
    elif pairs:
        bottom = "No interaction between these drugs was found in the label or reference texts. This is not proof of safety."
    else:
        bottom = ""
    result = {
        "engine": "label-db", "drugs": [c["name"] for c in chosen], "cards": cards, "interactions": graded,
        "no_interaction": [" + ".join(c["drugs"]) for c in pairs if c["severity"] in ("not_found", "none")],
        "counts": counts, "bottom_line": bottom, "labels": dict(SEVERITY_LABELS), "note": NOTE, "language": "English",
    }
    result["markdown"] = to_markdown(result)
    return result


def to_markdown(result: dict, clean=lambda text: text) -> str:
    """The check as text: drug pairs in full, the per-drug warnings as one line each."""
    out = []
    if result.get("bottom_line"):
        out.append(f"**Bottom line:** {result['bottom_line']}")
    cards = result.get("cards") or []
    for c in cards:
        if c["type"] != "Drug" or c["severity"] == "not_found":
            continue
        out += ["", f"### {' + '.join(c['drugs'])}",
                f"- **Severity:** {SEVERITY_EMOJI.get(c['severity'], '')} {c['severity_label']}",
                f"- **Warning:** {clean(c['warning'])}"]
        if c.get("management_list"):
            out.append("- **Clinical management:**")
            out += [f"  - {clean(m['text'])} ({clean(m['source'])})" for m in c["management_list"]]
        if c.get("mechanisms"):
            out.append(f"- **Probable mechanism:** {'; '.join(c['mechanisms'])}")
        if c.get("evidence"):
            out.append(f"- **Evidence:** {c['evidence']}")
        if c.get("sources"):
            out.append(f"- **Source:** {clean('; '.join(c['sources']))}")
    missing = [" + ".join(c["drugs"]) for c in cards if c["type"] == "Drug" and c["severity"] == "not_found"]
    if missing:
        out += ["", f"**No interaction found:** {', '.join(missing)}"]
    other = [c for c in cards if c["type"] != "Drug"]
    if other:
        out += ["", "### Alcohol, food, lab tests, pregnancy and breastfeeding"]
        for c in other:
            text = c["warning"]
            if c["type"] in ("Pregnancy", "Lactation") and len(text) > 260:
                text = text[:260].rsplit(" ", 1)[0] + "…"
            grade = "" if c["severity"] == "info" else f" {SEVERITY_EMOJI.get(c['severity'], '')} {c['severity_label']}:"
            out.append(f"- **{c['drugs'][0]} — {c['type']}:**{grade} {clean(text)}")
    if result.get("note"):
        out += ["", f"_{result['note']}_"]
    return "\n".join(out).strip()


_TG_MARKS = str.maketrans({"_": " ", "*": "", "`": "'", "[": "("})


def to_telegram_chunks(result: dict, limit: int = 3800) -> list[str]:
    """
    The check for a Telegram chat: legacy-Markdown text (label wording with
    its stray * _ [ taken out, so a message always parses), cut into
    messages at line ends.
    """
    text = to_markdown(result, clean=lambda t: t.translate(_TG_MARKS))
    text = re.sub(r"(?m)^\s*#{1,4}\s+(.+?)\s*$", lambda m: "*" + m.group(1).replace("*", "") + "*", text)
    text = re.sub(r"\*\*(.+?)\*\*", r"*\1*", text)
    chunks, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if len(cur) + len(line) + 1 > limit:
            chunks.append(cur)
            cur = line
        else:
            cur = cur + "\n" + line if cur else line
    if cur.strip():
        chunks.append(cur)
    return chunks
