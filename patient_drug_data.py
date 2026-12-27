"""
What the patient checks know about a drug, from the app's own files only.

No network call and no AI: the monograph in interaction_data/drug_reference.zip
gives dose adjustments, contraindications, precautions and pediatric use; the
interaction database gives the pregnancy text. Owner, 27 Dec 2026: the alerts
come from the app, not from live FDA labels.

get(name) -> {"_name", "_generic", "_classes", "_full", "_src", <section>: {"bullets": [...]}} or None.
"_full" is False when the app only holds the drug's interaction data.

level_hit() finds the line about reduced kidney or liver function that applies
to THIS patient: a line written for another range ("CrCl 10 to 30 mL/min" for a
patient at 45) is not shown as if it were theirs.
"""

import functools
import re

import drug_reference
import interaction_db

ADJUST, DOSING, CONTRA, PRECAUTIONS, BOXED, PEDIATRIC, PREGNANCY = (
    "Dose Adjustments", "Adult Dosing", "Contraindications", "Precautions", "Boxed Warning", "Pediatric Dosing", "Pregnancy")


def _lines(text: str) -> list[str]:
    return [x for x in (re.sub(r"^\s*[-•]\s*", "", line).strip() for line in (text or "").split("\n")) if x]


def _reference(names: list) -> dict | None:
    real = drug_reference.resolve_any(*names)
    if real is None:
        # "clopidogrel" when the monograph is listed under a salt ("Clopidogrel Bisulfate").
        for n in names:
            low = (n or "").strip().lower()
            if len(low) < 5:
                continue
            found = [d["name"] for d in drug_reference.search(low, 10)
                     if d["name"].lower().startswith(low + " ") and not re.search(r"[/,+]| and ", d["name"])]
            if len(found) == 1:
                real = found[0]
                break
    return drug_reference.lookup(real) if real else None


def _pregnancy_text(entry: dict | None) -> str:
    """The interaction database's pregnancy statement for exactly this drug's ingredients."""
    if not entry:
        return ""
    db = interaction_db._db()
    wanted = sorted(db.E[entry["id"]][1])
    return next((row[1] for row in db.PREG if sorted(row[0]) == wanted), "")


# Chemical names that contain another class's name: olanzapine is not a benzodiazepine, nor diazoxide a diuretic.
_MISLEADING = re.compile(r"(thieno|di)benzodiazepine", re.I)
_ODD_ONES = ("Diazoxide", "Glucagon")
_ODD_CLASS = re.compile(r"thiazide|beta-?adrenergic", re.I)


@functools.lru_cache(maxsize=600)
def get(name: str, alias: str | None = None) -> dict | None:
    """Treat the result as read-only: it is shared between calls."""
    entry = interaction_db.resolve_any(name, alias)
    ref = _reference([name, alias] + ([entry["name"]] if entry else []))
    if entry is None and ref:
        entry = interaction_db.resolve_any(ref["_name"])
    if entry is None and ref is None:
        return None
    label = ref["_name"] if ref else entry["name"]
    out = {"_name": label, "_generic": label, "_classes": [], "_full": bool(ref), "_src": {}}

    def put(field: str, bullets: list, source: str):
        if bullets:
            out[field] = {"bullets": bullets}
            out["_src"][field] = source

    category = []
    if ref:
        out["_classes"] = [c.strip() for c in ref["_reference"]["classes"].split(",")
                           if c.strip() and not _MISLEADING.search(c) and not (label.startswith(_ODD_ONES) and _ODD_CLASS.search(c))]
        text = {title: body for _topic, title, body in ref["_reference"]["sections"]}
        for field in (ADJUST, DOSING, CONTRA, PRECAUTIONS, PEDIATRIC):
            # The Health Canada version only where there is no other.
            put(field, _lines(text.get(field) or text.get(f"{field} (Health Canada)")), f"Drug reference, {field}")
        put(BOXED, _lines(next((b for t, b in text.items() if t.startswith("Boxed Warning")), "")), "Drug reference, Boxed Warning")
        before_feeding = re.split(r"Breast ?Feeding", text.get("Pregnancy and Lactation") or "")[0]
        category = ["Pregnancy category: " + x for x in _lines(before_feeding) if x.lower() != "pregnancy category"]
    stated = _pregnancy_text(entry)
    if stated:
        put(PREGNANCY, [stated], "FDA label text held in the app, Pregnancy")
        firm = [x for x in category if "contraindicated" in x.lower()]
        if firm:
            put("Pregnancy category", firm, "Drug reference, Pregnancy")
    else:
        put(PREGNANCY, category, "Drug reference, Pregnancy")
    return out


# ---------------------------------------------------------------------------
# The line that applies to this patient's kidney or liver function
# ---------------------------------------------------------------------------

_RENAL = re.compile(r"\brenal(ly)?\b|\bkidney|creatinine clearance|\bCrCl\b|\bCLcr\b|\be?GFR\b|dialysis", re.I)
_RENAL_STRICT = re.compile(
    r"(renal|kidney)\w*[^.;]{0,25}(impair|insufficien|dysfunction|disease|failure)|(impair|reduced|decreased|abnormal)\w*[^.;]{0,15}"
    r"(renal|kidney)|creatinine clearance|\bCrCl\b|\bCLcr\b|\be?GFR\b|anuri", re.I)
_LIVER = re.compile(r"(hepatic|liver)\w*[^.;]{0,25}(impair|insufficien|dysfunction|disease|failure)|"
                    r"(impaired|decreased|reduced) (hepatic|liver)|Child[- ]?Pugh|cirrhosis", re.I)
_DIALYSIS = re.compile(r"dialysis|\bCRRT\b|\bCAPD\b|\bCVV|\bPIRRT\b|renal replacement|\bESRD\b|end[- ]stage", re.I)
_CHILD = re.compile(r"pediatric|children|neonat|infant|adolescent|(less|younger) than 1[0-8] years", re.I)
_TOGETHER = re.compile(r"^(concomitant|concurrent|co-?admin|in combination)", re.I)

_NUM = r"(\d+(?:\.\d+)?)"
_UNIT = r"\s*(?:mL\s*(?:/|per)\s*min\w*)?"
_RANGES = re.compile(
    rf"(?P<between>{_NUM}{_UNIT}\s*(?:to|-|–|and|up to and including)\s*(?:less than |below |under |<\s*)?{_NUM})"
    rf"|(?P<under>(?:less than|lower than|below|under|up to|at or below|<|≤)\s*(?:or equal to\s*)?{_NUM})"
    rf"|(?P<over>(?:greater than|more than|higher than|above|over|at least|>|≥)\s*(?:or equal to\s*)?{_NUM})"
    rf"|(?P<orless>{_NUM}{_UNIT}\s*(?:or|and) (?:less|lower|below|under))"
    rf"|(?P<ormore>{_NUM}{_UNIT}\s*(?:or|and) (?:greater|more|higher|above|over))", re.I)
_KIDNEY_WORD = re.compile(r"(CrCl|CLcr|GFR|clearance)\b[^:;]{0,45}$", re.I)
_OTHER_UNIT = re.compile(r"\s*(mg|mcg|g\b|kg|%|hours?|hr|years?|days?|weeks?|months?|units?|times|doses?|mL(?!\s*(/|per)\s*min))", re.I)

_NO_CHANGE = re.compile(
    r"\bno (initial |specific |further )?(dos\w+ )?(adjustment|modification|change|reduction)|no need for|"
    r"(adjustment|modification|reduction|change)s? (is |are |was |were )?(not |un)(necessary|needed|required|recommended|warranted)", re.I)
_NO_INFO = re.compile(
    r"no (specific )?(\w+ )?(recommendation|information|data|guideline)|insufficient (information|data)|not (been )?(studied|evaluated|"
    r"established|available|provided)|recommendations are not provided|impact is unknown|is unknown|have not been conducted|calculation of", re.I)
_CONTRA_WORD = re.compile(r"contraindicat|do not (use|administer|give|initiate|start)|should not be (used|given)|must not", re.I)
_AVOID_WORD = re.compile(r"\bavoid|not (be )?recommended|:\s*(withhold or )?discontinue", re.I)
_SAYS_WHAT = re.compile(r"\d\s*(mg|mcg|g\b|%|mL|units?|hours?|hr|days?|tablet|dose)|every|caution|monitor|reduc|adjust|lower|decreas|small|initia|start|"
                        r"titrat|consider|withhold|interval|maximum|\bmax\b|limited|warranted|half|minimi[sz]e", re.I)


def _kidney_ranges(line: str) -> list[tuple[float, float]]:
    """The kidney-function ranges a line is written for, as (from, to). Doses and ages are not ranges."""
    text = re.sub(r"\s*/\s*1\.7\d?\s*m(\(2\)|²|2)?", "", line)
    out = []
    for m in _RANGES.finditer(text):
        after = text[m.end():m.end() + 14]
        kidney_unit = re.match(r"\s*mL\s*(/|per)\s*min", after, re.I) or re.search(r"mL\s*(/|per)\s*min", m.group(0), re.I)
        if not kidney_unit and (_OTHER_UNIT.match(after) or not _KIDNEY_WORD.search(text[:m.start()])):
            continue
        n = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", m.group(0))]
        if m.group("between"):
            out.append((min(n), max(n)))
        elif m.group("under") or m.group("orless"):
            out.append((0.0, n[0]))
        else:
            out.append((n[0], 1e9))
    return out


_SCR = re.compile(rf"(?:serum creatinine|\bSCr\b)\s*(?P<word>less than|below|greater than|above)?\s*{_NUM}\s*mg/dL(?P<tail> or (?:greater|higher|more|above|less|lower))?", re.I)


def _creatinine_fits(line: str, cr) -> bool | None:
    """Whether a line written for a serum creatinine ("1.5 mg/dL or greater") fits; None when it names none."""
    m = _SCR.search(line)
    if not m or cr is None:
        return None
    under = (m.group("word") or "").lower() in ("less than", "below") or re.search("less|lower", m.group("tail") or "", re.I)
    return cr < float(m.group(2)) if under else cr >= float(m.group(2))


def _words_kidney(line: str) -> list[tuple[float, float]]:
    head = line.split(":", 1)[0]
    found = [r for w, r in (("mild", (60, 89.9)), ("moderate", (30, 59.9)), ("severe", (0, 29.9))) if re.search(rf"\b{w}", head, re.I)]
    # "mild to severe" includes what lies between
    return [(min(a for a, _ in found), max(b for _, b in found))] if len(found) > 1 and " to " in head else found


_CLASSES = re.compile(r"Child[- ]?Pugh(?:\s*(?:class(?:es)?|score))?\s*:?\s*([ABC]\b(?:[\s,/]*(?:or|and|to|through)?\s*(?:class\s*)?[ABC]\b)*)", re.I)


def _liver_classes(line: str) -> set[str]:
    m = _CLASSES.search(line)
    if m:
        found = set(re.findall(r"\b[ABC]\b", m.group(1).upper()))
        return {"A", "B", "C"} if {"A", "C"} <= found else found
    head = line.split(":", 1)[0]
    found = {c for w, c in (("mild", "A"), ("moderate", "B"), ("severe", "C")) if re.search(rf"\b{w}", head, re.I)}
    return {"A", "B", "C"} if {"A", "C"} <= found and " to " in head else found


def _parts(line: str, kidney: bool) -> list[str]:
    """A line that lists several ranges in one breath, cut into one part per range."""
    if ";" in line and kidney and len(_kidney_ranges(line)) > 1:
        return [x.strip() for x in line.split(";") if x.strip()]
    return [line]


def _grade(field: str, text: str) -> str | None:
    """"contra", "avoid", "action", "none" (says nothing has to change) or None (says nothing useful)."""
    contra = bool(_CONTRA_WORD.search(text))
    if not contra and _NO_CHANGE.search(text):
        return "none"
    if contra or field == CONTRA:
        return "contra"
    if _AVOID_WORD.search(text):
        return "avoid"
    if field == ADJUST:
        silent = _NO_INFO.search(text) and not re.search(r"caution|unless[^.;]+then ", text, re.I)
        return "action" if _SAYS_WHAT.search(text) and not silent else None
    return "action" if re.search(r"caution|monitor|reduc|adjust|lower|increased risk|accumulat", text, re.I) else None


_TOPIC_HEAD = re.compile(r"^(\([^)]*\)\s*)?(renal|kidney|hepatic|liver)\s*(:|\()", re.I)
_CONDITIONAL = re.compile(r"concomitant|coadminist|in combination|associated with (previous|amox)|history of|hospitali[sz]ed", re.I)


def _on_topic(field: str, text: str, strict, kidney: bool) -> bool:
    """The line is ABOUT reduced function, not one that mentions it in passing (a rhabdomyolysis warning, say)."""
    head = text.split(": ", 1)[0] if ": " in text[:220] else text[:120]
    if field in (PRECAUTIONS, BOXED):
        return bool(strict.search(text[:200]))
    return bool(strict.search(head) or _TOPIC_HEAD.match(text) or (kidney and _kidney_ranges(text)))


def level_hit(sections: dict, kidney: dict | None = None, liver: str | None = None, adult: bool = True):
    """
    (field, line, grade, fit) for the firmest advice about this patient's level, or None.
    kidney: patients.kidney()'s dict; liver: "A", "B" or "C". fit is "exact" (written for this
    level), "general" (reduced function, no level named) or "worse" (the only advice is for a
    worse level than the patient's: worth knowing, not their dose).
    """
    strict = _RENAL_STRICT if kidney else _LIVER
    best, worse, settled = None, None, False
    for field in (ADJUST, CONTRA, BOXED, PRECAUTIONS):
        for line in (sections.get(field) or {}).get("bullets") or []:
            for text in _parts(line, bool(kidney)):
                if not _on_topic(field, text, strict, bool(kidney)) or "COVID" in text:
                    continue
                if (adult and _CHILD.search(text) and not re.search(r"\badults?\b", text, re.I)) or _TOGETHER.search(text):
                    continue
                exact = below = False
                if kidney:
                    ranges = _kidney_ranges(text)
                    value = kidney["egfr"] if re.search(r"GFR", text) and kidney["egfr"] is not None else kidney["value"]
                    if _DIALYSIS.search(text) and not ranges and kidney["value"] >= 15:
                        continue
                    if not ranges:
                        fits = _creatinine_fits(text, kidney.get("cr"))
                        if fits is False:
                            continue
                        exact = bool(fits)
                        ranges = None if fits else _words_kidney(text)
                    if ranges:
                        exact = any(a <= value <= b for a, b in ranges)
                        below = not exact and all(b < value for _, b in ranges)
                else:
                    classes = _liver_classes(text)
                    ranges = classes
                    if classes:
                        exact = liver in classes
                        below = not exact and all(c > liver for c in classes)
                grade = _grade(field, text)
                if ranges and not exact and not below:
                    continue
                if grade == "none":
                    settled = settled or exact
                    continue
                if grade is None:
                    continue
                score = ({"contra": 6, "avoid": 4, "action": 2}[grade] + (1 if exact else 0)
                         - (1 if field == PRECAUTIONS else 0) - (5 if _CONDITIONAL.search(text) else 0))
                found = (score, field, text if len(text) <= 340 else text[:340].rsplit(" ", 1)[0] + " …", grade,
                         "worse" if below else "exact" if exact else "general")
                if below:
                    worse = found if worse is None or score > worse[0] else worse
                else:
                    best = found if best is None or score > best[0] else best
    if best:
        return best[1:]
    if worse and not settled:
        return worse[1:]
    return None


_NOT_ESTABLISHED = re.compile(r"(safety|efficacy|effectiveness)[^.]{0,90}\bnot\b[^.]{0,25}\bestablished|not (recommended|approved|indicated)|"
                              r"contraindicated|do not use", re.I)
_AGE_LIMIT = re.compile(r"(?:younger than|less than|under|below|up to)\s*(\d+(?:\.\d+)?)\s*(year|month|week|day)", re.I)


def child_hit(sections: dict, age: float):
    """(field, line, grade) for a statement limiting use at this child's age, or None."""
    best = None
    for field in (CONTRA, BOXED, PEDIATRIC):
        for line in (sections.get(field) or {}).get("bullets") or []:
            limit = _AGE_LIMIT.search(line)
            if not (_CHILD.search(line) or limit or field == PEDIATRIC):
                continue
            if _TOGETHER.search(line) or (field == PEDIATRIC and (not _NOT_ESTABLISHED.search(line[:170]) or re.search(r"\d\s*(mg|mcg|mL)", line))):
                continue
            if field == BOXED and not _CONTRA_WORD.search(line):
                continue
            if limit and age >= float(limit.group(1)) / {"year": 1, "month": 12, "week": 52, "day": 365}[limit.group(2).lower()]:
                continue
            if not limit and re.search(r"neonat|premature|newborn|infant", line, re.I) and not re.search(r"child|pediatric", line, re.I) and age >= 2:
                continue
            grade = "contra" if field == CONTRA or _CONTRA_WORD.search(line) else "mention"
            if best is None or (grade == "contra" and best[2] != "contra"):
                best = (field, line[:340], grade)
    return best
