"""
AI layer for the 🔀 Drug Interactions checker (interaction_flow.py).

Two jobs, both grounded in real FDA data (openFDA via drug_lookup.py) rather
than Claude's own training knowledge of any specific drug:

  1. resolve_drug_name() -- when a typed name doesn't resolve directly via
     drug_lookup.lookup_drug() (a typo, a brand/trade name openFDA's
     brand_name field doesn't carry, or a name written in the user's own
     language), name_resolver names the real medication meant, so the flow
     can re-try the lookup and confirm with the user ("Did you mean X?")
     instead of failing outright. Claude is only ever asked WHICH drug was
     meant, never to describe or dose it -- the actual FDA label is still
     fetched fresh from openFDA once a name is confirmed.

  2. analyze_interactions() -- given each drug's own FDA-label Drug
     Interactions/Contraindications excerpts (the same drug_lookup.py data
     /dose shows verbatim), ask Claude to read them and describe, in plain
     language, what each label says (or doesn't say) about the others.
     This replaces interaction_flow.py's earlier raw-regex text search with
     a synthesized read of the SAME underlying FDA text, using the same
     "quote/summarize what's there, say plainly when it isn't" discipline
     drug_qa.py uses for single-drug Q&A.
"""

import asyncio
import hashlib
import json
import logging
import re

import ai_reuse
import cost_ledger
import interaction_classes
import interaction_rules
import name_resolver
import rxclass
from config import CLAUDE_MODEL
from model_choice import pick
from pdf_processor import client  # reuse the one Anthropic client instance

logger = logging.getLogger(__name__)

_RELEVANT_FIELD_LABELS = ["Drug Interactions", "Contraindications"]

_HEADING_RE = re.compile(r"(?m)^\s*#{1,4}\s+(.+?)\s*$")
_BOLD2_RE = re.compile(r"\*\*(.+?)\*\*")


def to_telegram_markdown(text: str) -> str:
    """The answer's '### A + B' headings and **bold** as Telegram's legacy Markdown (*bold*)."""
    text = _HEADING_RE.sub(lambda m: "*" + m.group(1).replace("*", "") + "*", text)
    return _BOLD2_RE.sub(r"*\1*", text)


class InteractionAIError(Exception):
    pass


def resolve_drug_name(raw_input: str) -> str | None:
    """
    Fallback ONLY -- call this after a direct drug_lookup.lookup_drug(raw_input)
    has already raised DrugNotFoundError. Returns the single most likely real
    medication name to re-try the lookup with, or None.

    Delegates to name_resolver, so a name typed in Persian/Arabic/Urdu
    resolves here exactly as it does everywhere else a drug name is typed.
    This flow adds drugs one at a time and confirms each with a yes/no, so
    it takes only the top candidate rather than offering the whole list.
    """
    try:
        names = name_resolver.resolve_drug_names(raw_input, limit=1)
    except name_resolver.NameResolverError as e:
        raise InteractionAIError(str(e))
    return names[0] if names else None


def _label_context(drug: dict, scale: float = 1.0) -> str:
    name, sections = drug["name"], drug["sections"]
    lines = [f"== {name} =="]
    generic = sections.get("_generic")
    if generic and generic.lower() != name.lower():
        lines.append(f"(generic name: {generic})")

    classes = drug.get("classes") or []
    if classes:
        lines.append("-- Drug classes (FDA label classes and NIH RxClass; for matching class-level statements) --")
        lines.extend(f"- {c}" for c in classes)

    profile = interaction_rules.fda_profile(drug)
    if profile:
        lines.append(f"-- FDA table of CYP/transporter interacting drugs (as of {interaction_rules.FDA_AS_OF}) --")
        lines.extend(profile)

    found = False
    for label in _RELEVANT_FIELD_LABELS:
        data = sections.get(label) or {}
        bullets = data.get("bullets") or []
        # Tables matter most here: many current labels put the actual
        # interaction list ("Table 4: Clinically Significant Drug
        # Interactions") in a table, and leaving them out made the model
        # report "neither label mentions X" about drugs the table names.
        tables = data.get("tables") or []
        if not bullets and not tables:
            continue
        found = True
        lines.append(f"-- {label} --")
        lines.extend(bullets)
        for i, block in enumerate(tables, 1):
            lines.append(f"[Table {i} from this section, verbatim; columns may be misaligned]")
            lines.append(block)
    if not found:
        lines.append("(No Drug Interactions or Contraindications section in this label.)")

    # Boxed warning, interaction-relevant warnings, metabolism/transporters
    # (drug_lookup.INTERACTION_EXTRA) -- shortened when many drugs are checked.
    for label, text in (sections.get("_interaction_extra") or {}).items():
        limit = max(400, int(len(text) * scale))
        if len(text) > limit:
            text = text[:limit].rsplit(" ", 1)[0] + " [...]"
        lines.append(f"-- {label} --")
        lines.append(text)
    return "\n".join(lines)


async def add_drug_classes(drugs: list[dict]) -> None:
    """
    Attach each drug's classes (d["classes"]): the label's own FDA classes
    plus NIH RxClass (rxclass.py), looked up in parallel. Never raises -- a
    failed lookup only means less to match class-level warnings against.
    """
    async def one(d):
        sections = d.get("sections") or {}
        own = list(sections.get("_pharm_classes") or [])
        try:
            extra = await rxclass.drug_classes(sections.get("_generic") or d["name"])
        except Exception:
            logger.exception("RxClass lookup failed for %r", d.get("name"))
            extra = []
        seen, merged = set(), []
        for c in own + extra:
            key = re.sub(r"\s*[\[(].*$", "", c.split(": ", 1)[-1]).strip().lower()
            if key and key not in seen:
                seen.add(key)
                merged.append(c)
        d["classes"] = merged[:25]

    await asyncio.gather(*(one(d) for d in drugs))



SEVERITY_EMOJI = {"contraindicated": "🔴", "major": "🟠", "moderate": "🟡", "minor": "🟢", "possible": "⚪"}
_EN_LABELS = {
    "bottom_line": "Bottom line", "severity": "Severity", "mechanism": "Mechanism", "effect": "What can happen",
    "management": "What to do", "source": "Source", "label_says": "Label says", "no_interaction":
    "No interaction found", "contraindicated": "Contraindicated", "major": "Major", "moderate": "Moderate",
    "minor": "Minor", "possible": "Possible — not graded by the labels",
}
_NOTE_EN = (
    "Based on FDA labels, the FDA CYP table, class rules and class data only -- not a substitute for a dedicated "
    "interaction database or a pharmacist. A label not mentioning something does not rule out an interaction."
)
_RANK = interaction_classes.RANK


def _all_findings(drugs: list[dict]) -> list[dict]:
    found = (
        interaction_rules.structured_findings(drugs)
        + interaction_classes.pd_findings(drugs)
        + interaction_classes.label_class_findings(drugs)
    )
    for i, f in enumerate(found, 1):
        f["id"] = f"F{i}"
    return found


def _findings_text(found: list[dict]) -> str:
    lines = []
    for f in found:
        sev = f["severity"]
        grade = f"MINIMUM severity {sev} (established; you may only raise it)" if f["floor"] else (
            f"suggested severity {sev} (from the label's wording)" if f.get("quote") else "not graded"
        )
        parts = [f"{f['id']} [{' + '.join(f['drugs'])}] {f['title']} -- {grade}."]
        for key in ("mechanism", "effect", "management"):
            if f.get(key):
                parts.append(f"{key}: {f[key]}")
        if f.get("quote"):
            parts.append(f'label text ({f.get("why")}): "{f["quote"]}"')
        parts.append(f"source: {f['source']}")
        lines.append(" | ".join(parts))
    return "\n".join(lines)


def _parse_json(raw: str) -> dict | None:
    raw = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.MULTILINE).strip()
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        data = json.loads(m.group(0) if m else raw)
    except (ValueError, AttributeError):
        return None
    return data if isinstance(data, dict) else None


def _match_name(name: str, names: list[str]) -> str:
    low = str(name or "").strip().lower()
    for n in names:
        if n.lower() == low:
            return n
    for n in names:
        if low and (low in n.lower() or n.lower() in low):
            return n
    return str(name or "").strip()


def _entry_from_findings(group: list[dict]) -> dict:
    top = max(group, key=lambda f: _RANK[f["severity"]])
    named = [f for f in group if not f.get("quote")]  # a rule's title says more than "Label statement"
    title = max(named, key=lambda f: _RANK[f["severity"]])["title"] if named else top["title"]
    return {
        "drugs": list(top["drugs"]), "severity": top["severity"], "title": title,
        "mechanism": next((f["mechanism"] for f in group if f.get("mechanism")), ""),
        "effect": next((f["effect"] for f in group if f.get("effect")), ""),
        "management": next((f["management"] for f in group if f.get("management")), ""),
        "sources": list(dict.fromkeys(f["source"] for f in group)),
    }


def _build_result(data: dict | None, drugs: list[dict], found: list[dict], language: str) -> dict:
    names = [d["name"] for d in drugs]
    data = data or {}
    entries = []
    for item in data.get("interactions") or []:
        if not isinstance(item, dict):
            continue
        ds = [_match_name(n, names) for n in (item.get("drugs") or []) if isinstance(n, str)]
        ds = list(dict.fromkeys(d for d in ds if d))
        if len(ds) < 2:
            continue
        sev = str(item.get("severity") or "possible").lower().strip()
        sev = sev if sev in _RANK else "possible"
        sources = item.get("sources") or []
        entries.append({
            "drugs": ds, "severity": sev, "title": str(item.get("title") or "")[:120],
            "mechanism": str(item.get("mechanism") or ""), "effect": str(item.get("effect") or ""),
            "management": str(item.get("management") or ""),
            "sources": [str(x) for x in sources][:6] if isinstance(sources, list) else [str(sources)],
            "_refs": {str(x) for x in (item.get("findings") or []) if isinstance(x, str)},
        })

    by_set = {}
    for e in entries:
        by_set.setdefault(frozenset(e["drugs"]), e)
    covered = set()
    for e in entries:
        covered |= e["_refs"]
    for f in found:
        e = by_set.get(frozenset(f["drugs"]))
        if e is None:
            continue
        covered.add(f["id"])
        # Established minimums: the AI may raise a severity, never lower it.
        if f["floor"] and _RANK[f["severity"]] > _RANK[e["severity"]]:
            e["severity"] = f["severity"]
    # Rule findings the AI left out still get their own block.
    missing = {}
    for f in found:
        if f["id"] not in covered:
            missing.setdefault(frozenset(f["drugs"]), []).append(f)
    for key, group in missing.items():
        e = _entry_from_findings(group)
        e["_refs"] = {f["id"] for f in group}
        entries.append(e)
        by_set[key] = e

    # The labels' own words, shown under each block.
    for e in entries:
        key = frozenset(e["drugs"])
        quotes = [f for f in found if f.get("quote") and frozenset(f["drugs"]) == key]
        quotes.sort(key=lambda f: -_RANK[f["severity"]])
        e["quotes"] = [{"source": f["source"], "text": f["quote"]} for f in quotes[:2]]
        e.pop("_refs", None)
    entries.sort(key=lambda e: (-_RANK[e["severity"]], len(e["drugs"])))

    flagged = {frozenset(e["drugs"]) for e in entries if len(e["drugs"]) == 2}
    no_ix = []
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            if frozenset((a, b)) not in flagged and not any({a, b} <= set(e["drugs"]) for e in entries):
                no_ix.append(f"{a} + {b}")

    labels = dict(_EN_LABELS)
    if isinstance(data.get("labels"), dict):
        labels.update({k: str(v) for k, v in data["labels"].items() if k in _EN_LABELS and v})
    bottom = str(data.get("bottom_line") or "").strip()
    if not bottom and entries:
        top = entries[0]
        bottom = f"{' + '.join(top['drugs'])}: {top['title']} ({labels[top['severity']]})."
    result = {
        "bottom_line": bottom, "interactions": entries, "no_interaction": no_ix,
        "labels": labels, "note": str(data.get("note") or "").strip() or _NOTE_EN, "language": language,
    }
    result["markdown"] = to_markdown(result)
    return result


def to_markdown(result: dict) -> str:
    L = result.get("labels") or _EN_LABELS
    out = []
    if result.get("bottom_line"):
        out.append(f"**{L['bottom_line']}:** {result['bottom_line']}")
    for e in result.get("interactions") or []:
        out.append("")
        out.append(f"### {' + '.join(e['drugs'])}")
        title = f" — {e['title']}" if e.get("title") else ""
        out.append(f"- **{L['severity']}:** {SEVERITY_EMOJI.get(e['severity'], '')} {L.get(e['severity'], e['severity'])}{title}")
        for key in ("mechanism", "effect", "management"):
            if e.get(key):
                out.append(f"- **{L[key]}:** {e[key]}")
        for q in e.get("quotes") or []:
            out.append(f"- **{L['label_says']}:** \"{q['text']}\" ({q['source']})")
        if e.get("sources"):
            out.append(f"- **{L['source']}:** {'; '.join(e['sources'])}")
    if result.get("no_interaction"):
        out += ["", f"**{L['no_interaction']}:** {', '.join(result['no_interaction'])}"]
    if result.get("note"):
        out += ["", f"_{result['note']}_"]
    return "\n".join(out).strip()


# The same drugs checked again within this long are answered from the saved
# result instead of a new AI call. Labels change rarely; three weeks keeps a
# revised label from being missed for long. The key also carries a digest of
# the label text itself, so a label that DID change is checked afresh at once.
_REUSE_SECONDS = 21 * 24 * 3600


def check_interactions(drugs: list[dict], language: str = "English") -> dict:
    """
    check_interactions_fresh(), reusing the saved result when these same
    drugs (same label text, same language) were checked recently. Only a
    result the AI actually wrote is saved -- never the rules-only fallback.
    """
    try:
        # Everything the prompt is built from, in a fixed order: the same
        # drugs typed in another order are the same check.
        scale = min(1.0, 5 / len(drugs))
        material = sorted(f"{d['name']}\n{_label_context(d, scale)}" for d in drugs)
        material += sorted(
            json.dumps([sorted(f["drugs"]), f["title"], f["severity"], f.get("floor"), f.get("quote"), f.get("source")],
                       default=str)
            for f in _all_findings(drugs)
        )
        key = [
            sorted(d["name"].lower() for d in drugs),
            language.strip().lower(),
            hashlib.sha1("\n\n".join(material).encode("utf-8")).hexdigest(),
        ]
    except Exception:
        logger.exception("Interaction reuse key failed (non-fatal)")
        key = None
    if key is not None:
        saved = ai_reuse.get("interactions", key, _REUSE_SECONDS)
        if saved is not None:
            return saved
    result, from_ai = _check_interactions(drugs, language)
    if from_ai and key is not None:
        ai_reuse.put("interactions", key, result)
    return result


def _check_interactions(drugs: list[dict], language: str = "English") -> tuple[dict, bool]:
    """
    Returns (result, whether the AI wrote it).

    drugs: [{"name", "sections": <drug_lookup.lookup_drug() result>, "classes": [...]}], at least 2.
    Returns {"bottom_line", "interactions": [{"drugs", "severity", "title", "mechanism", "effect",
    "management", "sources", "quotes"}], "no_interaction", "labels", "note", "markdown"}.

    The deterministic findings (class rules, high-priority list, FDA table,
    label sentences that name the other drug or its class) are computed
    first; the AI writes the blocks from them and from the label text, and
    every finding is guaranteed a block with at least its established
    severity even if the AI leaves it out.
    """
    names = [d["name"] for d in drugs]
    scale = min(1.0, 5 / len(drugs))
    context = "\n\n".join(_label_context(d, scale) for d in drugs)
    found = _all_findings(drugs)
    english = language.strip().lower() == "english"

    system_prompt = (
        f"You are checking for interactions between these medications: {', '.join(names)}. Below, for EACH "
        "drug, is text from its own official FDA label (openFDA): Drug Interactions, Contraindications, Boxed "
        "Warning, interaction-relevant Warnings and Metabolism/Pharmacokinetics, its drug classes (FDA label "
        "classes and NIH RxClass) and its entry in the FDA table of CYP/transporter interacting drugs. Above that "
        "are PRE-COMPUTED FINDINGS (F1, F2...) from fixed rules: pharmacodynamic class rules (bleeding, serotonin "
        "syndrome, CNS depression, hyperkalemia, QT, etc.), the high-priority DDI list, the FDA CYP table, and "
        "label sentences that name the other drug or a class it belongs to.\n"
        "Rules:\n"
        "1. Use ONLY this material and the findings -- never your own memorized knowledge of these drugs.\n"
        "2. Check EVERY pair. Every finding MUST be covered by an interaction entry for its drugs (list its id in "
        "\"findings\"); several findings for the same drugs go in ONE entry. A finding for three or more drugs gets "
        "its own entry with all of them.\n"
        "3. Severity is one of: contraindicated, major, moderate, minor, possible. A finding's MINIMUM severity "
        "may be raised by label wording, never lowered. Otherwise grade from the labels' wording: "
        "contraindicated = 'contraindicated'/'do not use'; major = 'avoid', boxed warning, serious/fatal; "
        "moderate = 'monitor', 'adjust dose', 'use with caution'; minor = 'not clinically significant'; "
        "possible = only an inference from classes or metabolism that no label grades (say what would make it "
        "relevant). Call an inhibitor strong/moderate/weak only when a label or the FDA table says so.\n"
        "4. Keep each field short (one or two plain sentences, for a phone screen). \"sources\": which label and "
        "section, 'FDA CYP table', 'High-priority DDI list', or the class rule named in the finding.\n"
        f"5. Write all text in {language}. Drug names and abbreviations (CYP3A4, QT, INR) stay as they are.\n"
        "6. Reply with ONLY a JSON object, no markdown fences:\n"
        '{"bottom_line": "one or two sentences: the most important finding(s) and what to do",\n'
        ' "interactions": [{"drugs": ["<exact name>", "<exact name>"], "severity": "major", "title": "<the problem '
        'in 2-5 words>", "mechanism": "...", "effect": "<what can happen>", "management": "<what to do; \'Not stated '
        'in the labels\' if absent>", "sources": ["..."], "findings": ["F1"]}],\n'
        ' "note": "<one line: based on FDA labels, the FDA CYP table and class rules only -- not a substitute for a '
        'dedicated interaction database or a pharmacist; a label not mentioning something does not rule it out>"'
        + ("" if english else
           ',\n "labels": {"bottom_line": "", "severity": "", "mechanism": "", "effect": "", "management": "", '
           '"source": "", "label_says": "", "no_interaction": "", "contraindicated": "", "major": "", '
           '"moderate": "", "minor": "", "possible": ""}  <- these English field names translated into '
           f"{language}: Bottom line, Severity, Mechanism, What can happen, What to do, Source, Label says, "
           "No interaction found, Contraindicated, Major, Moderate, Minor, Possible -- not graded by the labels")
        + "}\n"
        f"Use these exact drug names: {', '.join(names)}. Leave out pairs with no interaction.\n"
        + (f"\nPRE-COMPUTED FINDINGS:\n{_findings_text(found)}\n" if found else "\nPRE-COMPUTED FINDINGS: none.\n")
        + f"\nFDA LABEL MATERIAL:\n{context}"
    )

    try:
        response = client.messages.create(
            model=pick(CLAUDE_MODEL),
            # Thinking tokens would count against max_tokens, which is sized for the answer.
            thinking={"type": "disabled"},
            max_tokens=5000,
            system=system_prompt,
            messages=[{"role": "user", "content": f"Check interactions among: {', '.join(names)}"}],
        )
    except Exception:
        logger.exception("AI request failed")
        if found:  # the rule findings alone are still worth showing
            return _build_result(None, drugs, found, language), False
        raise InteractionAIError("The AI service didn't respond properly. Please try again in a moment.")

    try:
        cost_ledger.record_claude_response("interaction_analysis", response)
    except Exception:
        logger.exception("Cost ledger logging failed (non-fatal)")

    raw = "".join(block.text for block in response.content if block.type == "text").strip()
    data = _parse_json(raw)
    if data is None:
        logger.warning("Interaction check: unreadable JSON (%d chars)", len(raw))
        if not found:
            raise InteractionAIError("The AI's reply came back in an unreadable format. Please try again.")
    return _build_result(data, drugs, found, language), data is not None


def analyze_interactions(drugs: list[dict], language: str = "English") -> str:
    """The check as Markdown text (the Telegram flow)."""
    return check_interactions(drugs, language)["markdown"]
