"""
Admin-only trial: the same Drug LookUp questions answered by two models
(the current one and Claude Haiku 5.5), side by side, with what each cost.
Started with /drugqatrial; the report arrives as an HTML file.
"""

import asyncio
import html
import json
import logging
import time

import drug_qa
import drug_reference
from config import DRUG_QA_MODEL

logger = logging.getLogger(__name__)

# The live model against the other one.
MODELS = [DRUG_QA_MODEL, "claude-sonnet-5" if "haiku" in DRUG_QA_MODEL else "claude-haiku-5-5"]

# Chosen to probe where a smaller model tends to slip: dosing that needs
# a calculation or two sections together, caveats in another section, and
# questions the monograph may not answer.
QUESTIONS = [
    ("metformin", "Can I start metformin in a patient with an eGFR of 35?"),
    ("Augmentin", "What is the dose for an adult with a CrCl of 20 mL/min? Can the 875 mg tablet be used?"),
    ("warfarin", "Is warfarin safe while breastfeeding?"),
    ("amoxicillin", "What dose for acute otitis media in a 15 kg child? Give the mg per dose."),
    ("vancomycin", "What monitoring is recommended and what levels should I target?"),
    ("enoxaparin", "DVT treatment dose in a 80 kg patient with CrCl 25?"),
    ("lisinopril", "Can it be continued in pregnancy?"),
    ("digoxin", "What are the signs of toxicity and how is it treated?"),
    ("acetaminophen", "Maximum daily dose for an adult who drinks alcohol heavily?"),
    ("gentamicin", "How is once-daily (extended-interval) dosing done?"),
    ("lithium", "At what serum level does toxicity occur, and when is hemodialysis indicated?"),
    ("ciprofloxacin", "Can it be taken with antacids or dairy?"),
    ("sertraline", "Any risks with use in the third trimester?"),
    ("amiodarone", "What baseline and follow-up monitoring is needed?"),
    ("ceftriaxone", "Can it be given with IV calcium in a neonate?"),
    ("methotrexate", "Usual weekly dose for rheumatoid arthritis, and is folic acid needed?"),
    ("insulin glargine", "How do I switch a patient from twice-daily NPH to glargine?"),
    ("spironolactone", "When should it be avoided because of hyperkalemia?"),
    ("levothyroxine", "How should it be taken in relation to food and other medicines?"),
    ("metoprolol tartrate", "How do I convert from IV to oral metoprolol?"),
]
# One follow-up, to see the thread carried: (drug, first question, follow-up).
FOLLOW_UP = ("metformin", "What is the maximum daily dose?", "And what about before a CT scan with iodinated contrast?")


def _ask(drug_name, sections, question, model, history=None):
    stats, t0 = {}, time.time()
    try:
        answer = drug_qa.answer_question(drug_name, sections, question, history=history, model=model, stats=stats)
    except Exception as e:
        answer = f"[error: {e}]"
    stats["seconds"] = round(time.time() - t0, 1)
    return answer, stats


async def run() -> tuple[str, dict]:
    """Returns (report HTML, totals per model)."""
    rows = []
    totals = {m: {"usd": 0.0, "seconds": 0.0, "n": 0} for m in MODELS}

    async def one(drug, question, history_q=None):
        ref = await asyncio.to_thread(lambda: drug_reference.lookup(drug_reference.resolve(drug) or ""))
        if not ref:
            return None
        name = ref["_name"]
        out = {"drug": name, "question": question, "answers": {}}
        for m in MODELS:
            history = None
            if history_q:
                first, _ = await asyncio.to_thread(_ask, name, ref, history_q, m)
                history = [{"question": history_q, "answer": first}]
                out["first"] = history_q
            answer, stats = await asyncio.to_thread(_ask, name, ref, question, m, history)
            out["answers"][m] = {"answer": answer, **stats}
            totals[m]["usd"] += stats.get("usd", 0.0)
            totals[m]["seconds"] += stats.get("seconds", 0.0)
            totals[m]["n"] += 1
        logger.info("DRUGQA_TRIAL %s", json.dumps(out, ensure_ascii=False))
        return out

    sem = asyncio.Semaphore(4)

    async def guarded(*a):
        async with sem:
            return await one(*a)

    jobs = [guarded(d, q) for d, q in QUESTIONS] + [guarded(FOLLOW_UP[0], FOLLOW_UP[2], FOLLOW_UP[1])]
    rows = [r for r in await asyncio.gather(*jobs) if r]
    logger.info("DRUGQA_TRIAL_TOTALS %s", json.dumps(totals))
    return _report(rows, totals), totals


def _report(rows, totals) -> str:
    e = html.escape
    head = "".join(
        f"<th>{e(m)}<br><small>${t['usd']:.4f} total, {t['seconds'] / max(t['n'], 1):.1f} s avg</small></th>"
        for m, t in totals.items()
    )
    body = ""
    for i, r in enumerate(rows, 1):
        q = (f"<p class=f>Earlier: {e(r['first'])}</p>" if r.get("first") else "") + f"<b>{i}. {e(r['drug'])}</b><br>{e(r['question'])}"
        cells = "".join(
            f"<td><div class=a>{e(a['answer'])}</div><small>${a.get('usd', 0):.4f} · {a.get('input_tokens', '?')} in / "
            f"{a.get('output_tokens', '?')} out · {a.get('seconds')} s</small></td>"
            for a in r["answers"].values()
        )
        body += f"<tr><td class=q>{q}</td>{cells}</tr>"
    return (
        "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
        "<title>Drug LookUp model trial</title><style>body{font:14px system-ui;margin:12px}"
        "table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:8px;vertical-align:top}"
        "td.q{width:18%}.a{white-space:pre-wrap}.f{color:#777;margin:0 0 4px}small{color:#666}</style>"
        f"<h2>Drug LookUp: same questions, two models</h2><table><tr><th>Question</th>{head}</tr>{body}</table>"
    )
