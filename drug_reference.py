"""
The drug reference: 2,887 drug monographs (dosing, safety, pregnancy and
lactation, monitoring, mechanism, pharmacokinetics, toxicology, how
supplied), the source Drug LookUp answers from.

interaction_data/drug_reference.zip holds index.json -- one row per drug:
[name, "brand, brand", "class, class", "route, route"] -- and d/<i>.json,
that drug's sections as [[topic, section title, text], ...]. Only the index
is kept in memory; a drug's sections are read from the zip when asked for.

lookup() returns the same kind of dict drug_lookup.lookup_drug() does
("_name" and friends), with the monograph under "_reference", so the chat
flow and the mini app can carry it the same way. drug_qa.answer_question
reads "_reference" when it is there.
"""

import json
import logging
import os
import re
import threading
import zipfile

logger = logging.getLogger(__name__)

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "interaction_data", "drug_reference.zip")
SOURCE_LABEL = "Drug Reference"
VIEW_ONLY = {"References"}  # shown in the monograph view, left out of what answers are written from

_lock = threading.Lock()
_index = None      # [[name, brands, classes, routes], ...]
_exact = None      # lowercase name / brand / base name -> row
_lc = None         # lowercase names, for search

_SALTS = {
    "hydrochloride", "hcl", "sodium", "potassium", "calcium", "magnesium", "succinate", "tartrate", "maleate", "fumarate",
    "mesylate", "besylate", "sulfate", "phosphate", "acetate", "citrate", "bromide", "chloride", "nitrate", "tosylate",
    "dihydrate", "monohydrate", "hydrobromide", "bitartrate", "malate", "pamoate", "disodium", "hemifumarate",
    "er", "xr", "sr", "xl", "cr", "la", "dr", "ec", "odt", "tablets", "tablet", "capsules", "capsule", "injection",
    "oral", "solution", "suspension",
}
_PART_SPLIT = re.compile(r"\s*(?:/|\+|&|\band\b|\bwith\b)\s*")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _load() -> None:
    global _index, _exact, _lc
    if _index is not None:
        return
    with _lock:
        if _index is not None:
            return
        with zipfile.ZipFile(_PATH) as z:
            index = json.loads(z.read("index.json"))
        exact = {}
        for i, row in enumerate(index):
            exact.setdefault(_norm(row[0]), i)
        for i, row in enumerate(index):
            base = _strip_salts(_norm(row[0]))
            if base:
                exact.setdefault(base, i)
        for i, row in enumerate(index):
            # "Insulin Glargine, Recombinant" also answers to "insulin glargine".
            if "/" not in row[0] and "," in row[0]:
                exact.setdefault(_strip_salts(_norm(row[0].split(",")[0])), i)
        for i, row in enumerate(index):
            for brand in (row[1] or "").split(", "):
                if brand.strip():
                    exact.setdefault(_norm(brand), i)
        _lc = [_norm(r[0]) for r in index]
        _exact = exact
        _index = index
        logger.info("Drug reference loaded: %d drugs", len(index))


def warm() -> None:
    try:
        _load()
    except Exception:
        logger.exception("Drug reference failed to load")


def _strip_salts(v: str) -> str:
    words = v.split(" ")
    while len(words) > 1 and words[-1] in _SALTS:
        words.pop()
    return " ".join(words)


def _find(v: str):
    i = _exact.get(v)
    if i is None:
        base = _strip_salts(v)
        if base != v:
            i = _exact.get(base)
    return i


def resolve(name: str) -> str | None:
    """The reference's own name for a typed drug name or brand, or None."""
    _load()
    v = _norm(name)
    if not v:
        return None
    i = _find(v)
    if i is None:
        parts = [p for p in _PART_SPLIT.split(v) if p]
        if len(parts) > 1:
            # "amoxicillin and clavulanate" -> "Amoxicillin/Clavulanate Potassium"
            want = {_strip_salts(p) for p in parts}
            for k, row in enumerate(_index):
                got = {_strip_salts(_norm(p)) for p in row[0].split("/")}
                if got == want:
                    i = k
                    break
    return _index[i][0] if i is not None else None


def resolve_any(*names) -> str | None:
    for n in names:
        if isinstance(n, str) and n.strip():
            hit = resolve(n)
            if hit:
                return hit
    return None


def search(query: str, limit: int = 10) -> list[dict]:
    """Names starting with the text, then containing it, then brand matches. [{name, hint}]"""
    _load()
    v = _norm(query)
    if len(v) < 2:
        return []
    a, b, c = [], [], []
    for i, n in enumerate(_lc):
        if n.startswith(v):
            a.append(i)
        elif v in n:
            b.append(i)
        elif v in (_index[i][1] or "").lower():
            c.append(i)
    a.sort(key=lambda i: len(_lc[i]))
    out = []
    for i in (a + b + c)[:limit]:
        brands = [x for x in (_index[i][1] or "").split(", ") if x]
        hit = next((x for x in brands if v in x.lower()), None) if v not in _lc[i] else None
        out.append({"name": _index[i][0], "hint": hit or ", ".join(brands[:3])})
    return out


def lookup(name: str) -> dict | None:
    """The monograph for a drug name or brand, shaped like a drug_lookup result, or None."""
    real = resolve(name)
    if real is None:
        return None
    i = _exact[_norm(real)]
    row = _index[i]
    with zipfile.ZipFile(_PATH) as z:
        sections = json.loads(z.read(f"d/{i}.json"))
    return {
        "_name": row[0], "_generic": row[0], "_source": SOURCE_LABEL,
        "_reference": {"name": row[0], "brands": row[1], "classes": row[2], "routes": row[3], "sections": sections},
    }


def public(ref: dict) -> dict:
    """The monograph as the mini app shows it."""
    return {
        "name": ref["name"], "brands": ref.get("brands") or "", "classes": ref.get("classes") or "",
        "routes": ref.get("routes") or "",
        "sections": [{"topic": t, "title": title, "text": text} for t, title, text in ref["sections"]],
    }


# ---------------------------------------------------------------------------
# The text an answer is written from
# ---------------------------------------------------------------------------

# A monograph up to this size goes in whole (all do today: the median is
# about 17,000 characters; at 60,000, 41 lost sections such as enoxaparin's
# contraindications and boxed warning). A longer one keeps its most relevant sections up to
# this budget, and the rest are listed by name so the answer can say what
# was left out rather than "the reference doesn't say".
CONTEXT_CHARS = 125_000  # every monograph fits (the largest is ~118,000)

_WORD = re.compile(r"[a-z0-9]+")
_STOP = {
    "the", "a", "an", "of", "in", "on", "for", "to", "and", "or", "is", "are", "be", "can", "it", "its", "with", "what",
    "how", "does", "do", "should", "this", "that", "i", "my", "patient", "patients", "drug", "use", "used", "when",
    "which", "there", "any", "about", "give", "take", "much", "many",
}
# Question words that point at a section the wording itself may not contain.
_HINTS = {
    "dose": ("dosing", "dose adjustments", "administration"), "dosing": ("dosing", "dose adjustments"),
    "renal": ("dose adjustments",), "kidney": ("dose adjustments",), "egfr": ("dose adjustments",), "crcl": ("dose adjustments",),
    "hepatic": ("dose adjustments",), "liver": ("dose adjustments",),
    "pregnancy": ("pregnancy",), "pregnant": ("pregnancy",), "breastfeeding": ("pregnancy",), "lactation": ("pregnancy",),
    "side": ("adverse effects",), "adverse": ("adverse effects",), "effects": ("adverse effects",),
    "contraindications": ("contraindications",), "contraindicated": ("contraindications",),
    "interaction": ("precautions", "contraindications"), "interactions": ("precautions", "contraindications"),
    "monitor": ("monitoring",), "monitoring": ("monitoring",), "overdose": ("toxicology", "range of toxicity", "treatment"),
    "toxicity": ("toxicology", "range of toxicity"), "mechanism": ("mechanism",), "half": ("pharmacokinetics",),
    "kinetics": ("pharmacokinetics",), "children": ("pediatric",), "child": ("pediatric",), "pediatric": ("pediatric",),
    "neonate": ("pediatric",), "brand": ("trade names", "how supplied"), "strength": ("how supplied",),
    "available": ("how supplied",), "indication": ("indications",), "indications": ("indications",),
}


def _words(text: str) -> set:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOP and len(w) > 1}


def context(ref: dict, question: str = "", history: list[dict] | None = None) -> str:
    """The monograph as one text block, cut to CONTEXT_CHARS by relevance to the question if it is longer."""
    head = [f"Drug: {ref['name']}"]
    if ref.get("brands"):
        head.append(f"Brand names: {ref['brands']}")
    if ref.get("classes"):
        head.append(f"Class: {ref['classes']}")
    if ref.get("routes"):
        head.append(f"Route: {ref['routes']}")
    # The reference list is for reading, not for answering from.
    blocks = [
        (f"== {t} > {title} ==" if t and t != title else f"== {title} ==", text)
        for t, title, text in ref["sections"] if title not in VIEW_ONLY
    ]
    total = sum(len(h) + len(b) + 2 for h, b in blocks)
    if total <= CONTEXT_CHARS:
        return "\n".join(head) + "\n\n" + "\n\n".join(f"{h}\n{b}" for h, b in blocks)

    asked = " ".join([question] + [t.get("question", "") for t in (history or [])[-2:]])
    q = _words(asked)
    hinted = {s for w in q for s in _HINTS.get(w, ())}

    def score(item):
        h, b = item
        hl = h.lower()
        s = 3 * len(q & _words(h)) + min(len(q & _words(b)), 12)
        if any(x in hl for x in hinted):
            s += 8
        if "dosing" in hl or "contraindications" in hl:
            s += 1  # what most questions end up needing
        return s

    order = sorted(range(len(blocks)), key=lambda k: -score(blocks[k]))
    keep, used = set(), 0
    for k in order:
        size = len(blocks[k][0]) + len(blocks[k][1]) + 2
        if used + size > CONTEXT_CHARS:
            if not keep:  # one huge section: keep its start
                keep.add(k)
                used = CONTEXT_CHARS
            continue
        keep.add(k)
        used += size
    parts = []
    for k, (h, b) in enumerate(blocks):
        if k in keep:
            parts.append(f"{h}\n{b[:CONTEXT_CHARS]}")
    left = [blocks[k][0].strip("= ") for k in range(len(blocks)) if k not in keep]
    note = ("\n\n[Sections of this monograph not included here because of length: " + "; ".join(left) + "]") if left else ""
    return "\n".join(head) + "\n\n" + "\n\n".join(parts) + note
