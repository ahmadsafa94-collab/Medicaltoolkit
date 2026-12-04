"""
Admin-only trial: patient-case feedback (case_practice.grade) written by
the current model and by Claude Haiku 5.5 for the same answers, side by
side, with cost. Started with /casetrial; the report arrives as HTML.

Uses real finished cases on the server with the trainee's own answer; if
there are fewer than CASES, stored cases are topped up with a made-up
answer (alternately the right diagnosis and a differential), so grading
both a correct and a wrong answer gets tested. Nothing is saved to cases.
"""

import asyncio
import html
import json
import logging
import os
import time

import case_practice as cp
from config import CASE_FEEDBACK_MODEL, CLAUDE_MODEL, STORAGE_DIR

logger = logging.getLogger(__name__)

MODELS = [CASE_FEEDBACK_MODEL, CLAUDE_MODEL if "haiku" in CASE_FEEDBACK_MODEL else "claude-haiku-5-5"]
CASES = 10


def _stored_cases() -> list[dict]:
    """Every stored case (finished first, then the most recent), one per hidden case sheet."""
    found = []
    for entry in os.listdir(STORAGE_DIR):
        folder = os.path.join(STORAGE_DIR, entry, "cases")
        if not entry.isdigit() or not os.path.isdir(folder):
            continue
        for name in os.listdir(folder):
            if name.endswith(".json"):
                case = cp._read_json(os.path.join(folder, name), None)
                if case and case.get("hidden"):
                    found.append(case)
    pool_dir = os.path.join(STORAGE_DIR, "_case_pool")
    if os.path.isdir(pool_dir):
        for name in os.listdir(pool_dir):
            if name.endswith(".json"):
                for e in cp._read_json(os.path.join(pool_dir, name), []):
                    found.append({"hidden": e["hidden"], "messages": [], "chapter_title": "(pooled case)",
                                  "language": "English", "created_at": 0})
    found.sort(key=lambda c: (not (c.get("feedback") and c.get("answer")), -(c.get("created_at") or 0)))
    out, seen = [], set()
    for c in found:
        key = (c["hidden"].get("diagnosis"), c["hidden"].get("opening"))
        if key not in seen:
            seen.add(key)
            out.append(c)
    return out


def _jobs() -> list[tuple[dict, str, str, str]]:
    """(case, diagnosis, plan, where the answer came from)"""
    jobs, made_up = [], 0
    for c in _stored_cases():
        if len(jobs) >= CASES:
            break
        a = c.get("answer") if c.get("feedback") else None
        if a:
            jobs.append((c, a.get("diagnosis") or "", a.get("plan") or "", "trainee's real answer"))
            continue
        h = c["hidden"]
        if made_up % 2 == 0 or not h.get("differentials"):
            plan = (h.get("management") or "").split("\n")[0][:300]
            jobs.append((c, h["diagnosis"], plan, "made up: the right diagnosis"))
        else:
            jobs.append((c, h["differentials"][0], "Supportive care, review in clinic in two weeks.",
                         "made up: a differential (wrong)"))
        made_up += 1
    return jobs


def _grade(case, dx, plan, model):
    stats, t0 = {}, time.time()
    try:
        fb = cp.grade(case, dx, plan, model=model, purpose="case_trial", stats=stats)
    except Exception as e:
        fb = {"error": str(e)}
    stats["seconds"] = round(time.time() - t0, 1)
    return fb, stats


async def run() -> tuple[str, dict]:
    jobs = await asyncio.to_thread(_jobs)
    totals = {m: {"usd": 0.0, "seconds": 0.0, "n": 0} for m in MODELS}
    sem = asyncio.Semaphore(3)

    async def one(job):
        case, dx, plan, source = job
        async with sem:
            out = {"case": case, "dx": dx, "plan": plan, "source": source, "results": {}}
            for m in MODELS:
                fb, stats = await asyncio.to_thread(_grade, case, dx, plan, m)
                out["results"][m] = {"feedback": fb, **stats}
                totals[m]["usd"] += stats.get("usd", 0.0)
                totals[m]["seconds"] += stats["seconds"]
                totals[m]["n"] += 1
            logger.info("CASE_TRIAL %s", json.dumps({
                "diagnosis": case["hidden"].get("diagnosis"), "answer": dx, "source": source,
                "results": {m: r["feedback"] for m, r in out["results"].items()},
            }, ensure_ascii=False))
            return out

    rows = await asyncio.gather(*[one(j) for j in jobs])
    logger.info("CASE_TRIAL_TOTALS %s", json.dumps(totals))
    return _report(rows, totals), totals


def _fb_html(r: dict) -> str:
    e = html.escape
    fb = r["feedback"]
    if fb.get("error"):
        return f"<b>Error:</b> {e(fb['error'])}"

    def lst(title, items):
        return f"<p><b>{title}</b></p><ul>{''.join(f'<li>{e(x)}</li>' for x in items)}</ul>" if items else ""

    return (
        f"<p><b>{e(fb.get('verdict', ''))}</b> · <b>{fb.get('score')}</b>/100</p>"
        f"<p>{e(fb.get('diagnosis_comment') or '')}</p>" + lst("Did well", fb.get("did_well"))
        + lst("Missed", fb.get("missed")) + f"<p><b>Plan:</b> {e(fb.get('plan_comment') or '')}</p>"
        f"<small>${r.get('usd', 0):.4f} · {r.get('input_tokens', '?')} in / {r.get('output_tokens', '?')} out · "
        f"{r.get('seconds')} s</small>"
    )


def _report(rows, totals) -> str:
    e = html.escape
    head = "".join(
        f"<th>{e(m)}<br><small>${t['usd']:.4f} total, {t['seconds'] / max(t['n'], 1):.1f} s avg</small></th>"
        for m, t in totals.items()
    )
    body = ""
    for i, r in enumerate(rows, 1):
        h = r["case"]["hidden"]
        turns = sum(1 for m in r["case"].get("messages") or [] if m["role"] == "student")
        q = (f"<b>{i}. {e(h.get('diagnosis', ''))}</b><br><small>{e(r['case'].get('chapter_title', ''))} · "
             f"{turns} questions asked</small><p><b>Answer</b> ({e(r['source'])}):<br>{e(r['dx'])}</p>"
             f"<p><b>Plan:</b> {e(r['plan'])}</p>")
        body += f"<tr><td class=q>{q}</td>{''.join(f'<td>{_fb_html(x)}</td>' for x in r['results'].values())}</tr>"
    return (
        "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
        "<title>Case feedback model trial</title><style>body{font:14px system-ui;margin:12px}"
        "table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:8px;vertical-align:top}"
        "td.q{width:22%}ul{padding-left:18px;margin:4px 0}small{color:#666}</style>"
        f"<h2>Patient-case feedback: same answers, two models</h2><table><tr><th>Case</th>{head}</tr>{body}</table>"
    )
