"""
Admin-only trial: every feature that still runs on the main model, run on
the same real inputs by the main model and by Claude Haiku 5.5, side by side
with what each cost. Started with /modeltrial; the report arrives as an HTML
file. The model is switched per task (model_choice), so users' requests
running at the same time are not affected, and the spend is logged under
"model_trial".
"""

import asyncio
import html
import json
import logging
import os
import time

import book_store
import case_practice
import chapter_ai
import cost_ledger
import interaction_ai
import library
import model_choice
import patients
import pdf_processor
import pdf_qa
import quiz_ai
import reader_tools
import shared_library
from config import CLAUDE_MODEL, STORAGE_DIR

logger = logging.getLogger(__name__)

MODELS = [CLAUDE_MODEL, "claude-haiku-5-5"]
STEP_TIMEOUT = 300

# Made-up patients that probe dosing in kidney impairment, pregnancy, the
# elderly and well-known dangerous combinations.
PATIENTS = [
    {"label": "T1", "age": 72, "sex": "F", "weight": 60, "cr": 1.8, "diagnoses": ["atrial fibrillation", "type 2 diabetes", "UTI"],
     "drugs": [{"name": "warfarin", "dose": "5 mg daily"}, {"name": "amiodarone", "dose": "200 mg daily"},
               {"name": "ciprofloxacin", "dose": "500 mg twice daily"}, {"name": "metformin", "dose": "1000 mg twice daily"}]},
    {"label": "T2", "age": 45, "sex": "M", "weight": 90, "cr": 1.0, "diagnoses": ["depression", "back pain", "MRSA cellulitis"],
     "drugs": [{"name": "sertraline", "dose": "100 mg daily"}, {"name": "tramadol", "dose": "100 mg every 4 hours"},
               {"name": "linezolid", "dose": "600 mg twice daily"}]},
    {"label": "T3", "age": 31, "sex": "F", "weight": 65, "cr": 0.7, "pregnant": True,
     "diagnoses": ["hypertension", "rheumatoid arthritis", "hyperlipidaemia"],
     "drugs": [{"name": "lisinopril", "dose": "20 mg daily"}, {"name": "methotrexate", "dose": "15 mg weekly"},
               {"name": "atorvastatin", "dose": "40 mg daily"}]},
    {"label": "T4", "age": 81, "sex": "M", "weight": 68, "cr": 2.4, "diagnoses": ["heart failure", "AF"],
     "drugs": [{"name": "digoxin", "dose": "0.25 mg daily"}, {"name": "spironolactone", "dose": "50 mg daily"},
               {"name": "lisinopril", "dose": "40 mg daily"}, {"name": "potassium chloride", "dose": "20 mEq twice daily"}]},
]


def _books(n: int = 2) -> list[tuple[str, dict]]:
    """Specialty-library books with chapters and a search index, the ones with most chapters first."""
    out = []
    for bid, b in shared_library.list_books().items():
        chs = b.get("chapters") or []
        if len(chs) >= 4 and b.get("pdf_path") and pdf_qa.load_index(bid) is not None:
            out.append((bid, b))
    out.sort(key=lambda x: -len(x[1].get("chapters") or []))
    return out[:n]


def _chapters(book: dict) -> list[dict]:
    """Two chapters from the body of the book (not the front matter or the index)."""
    chs = book["chapters"]
    return [chs[len(chs) // 3], chs[(2 * len(chs)) // 3]]


def _real_questions(book_ids: set, limit: int = 6) -> list[tuple[str, str]]:
    """Questions users really asked about these books: (book_id, question)."""
    found = []
    try:
        for entry in os.listdir(STORAGE_DIR):
            if not entry.isdigit():
                continue
            uid = int(entry)
            for bid in book_ids:
                for s in library._load_qa_sessions(uid, bid):
                    for t in s.get("turns") or []:
                        q = (t.get("question") or "").strip()
                        if 15 < len(q) < 300:
                            found.append((bid, q))
    except OSError:
        pass
    seen, out = set(), []
    for bid, q in found[::-1]:  # newest last in each session: take recent ones first
        if q.lower() not in seen:
            seen.add(q.lower())
            out.append((bid, q))
    return out[:limit]


def _text(chapter_text_args):
    pdf_path, ch = chapter_text_args
    book_store.ensure_local(pdf_path)
    return chapter_ai.extract_text_for_page_range(pdf_path, ch["start_page"], ch["end_page"])


async def _run(fn, model):
    """fn() on `model`, in a thread: (output or error text, stats)."""
    t0 = time.time()
    with model_choice.using(model) as tally:
        try:
            out = await asyncio.wait_for(asyncio.to_thread(fn), timeout=STEP_TIMEOUT)
        except Exception as e:
            out = f"[error: {type(e).__name__}: {e}]"
    return out, {**tally, "seconds": round(time.time() - t0, 1)}


async def _run_async(coro_fn, model):
    t0 = time.time()
    with model_choice.using(model) as tally:
        try:
            out = await asyncio.wait_for(coro_fn(), timeout=STEP_TIMEOUT)
        except Exception as e:
            out = f"[error: {type(e).__name__}: {e}]"
    return out, {**tally, "seconds": round(time.time() - t0, 1)}


def _fmt(value) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, indent=1)


async def _items() -> list[tuple[str, str, callable]]:
    """(feature, what the input is, runner(model) -> awaitable (output, stats))."""
    import webapp_api  # same process; for the patients' drug labels

    items = []
    books = await asyncio.to_thread(_books)
    for bid, book in books:
        title, pdf = book["title"], book["pdf_path"]
        await asyncio.to_thread(book_store.ensure_local, pdf)
        for ch in _chapters(book):
            text, trunc = await asyncio.to_thread(_text, (pdf, ch))
            label = f"{title} · {ch['title']}"
            items += [
                ("Chapter summary", label,
                 lambda m, t=ch["title"], x=text, tr=trunc: _run(lambda: chapter_ai.summarize_chapter(t, x, tr), m)),
                ("Flashcards", label,
                 lambda m, t=ch["title"], x=text: _run(lambda: chapter_ai.generate_flashcards(t, x, 10), m)),
                ("Mnemonics", label,
                 lambda m, t=ch["title"], x=text: _run(lambda: chapter_ai.generate_mnemonics(t, x), m)),
                ("Quiz", label,
                 lambda m, c=ch, b=title, p=pdf: _run(lambda: quiz_ai.generate_quiz(b, p, [c], "medium", 5), m)),
                ("Patient case (writing the case)", label,
                 lambda m, c=ch, b=title, p=pdf: _run(lambda: case_practice._write_case(b, p, c, "resident", "English"), m)),
            ]
        # Explain a passage: one from the middle of each chosen chapter.
        pages = await asyncio.to_thread(reader_tools.page_texts, bid, pdf)
        for ch in _chapters(book):
            pg = min(len(pages), max(1, (ch["start_page"] + ch["end_page"]) // 2))
            page_text = pages[pg - 1] if pages else ""
            passage = page_text[len(page_text) // 3: len(page_text) // 3 + 450].strip()
            if len(passage) > 100:
                items.append(("Explain a passage", f"{title}, page {pg}: “{passage[:120]}…”",
                              lambda m, b=title, p=pg, s=passage, c=page_text:
                              _run(lambda: reader_tools.explain(b, p, s, c), m)))
    # Ask: users' real questions, else questions built from chapter titles.
    asks = await asyncio.to_thread(_real_questions, {b for b, _ in books})
    if len(asks) < 4:
        for bid, book in books:
            for ch in _chapters(book):
                asks.append((bid, f"What are the key points of diagnosis and management in {ch['title']}?"))
    titles = {b: bk["title"] for b, bk in books}
    for bid, q in asks[:6]:
        items.append(("Ask a book", f"{titles.get(bid, bid)}: {q}",
                      lambda m, b=bid, q=q: _run_async(lambda: pdf_qa.answer_question(b, q, title=titles.get(b)), m)))
    # Chapter detection on upload: the first book, against the chapters it has now.
    if books:
        bid, book = books[0]
        previews = await asyncio.to_thread(pdf_processor.extract_page_previews, book["pdf_path"])
        items.append(("Chapter detection (upload)", f"{book['title']} ({len(book['chapters'])} chapters now)",
                      lambda m, pv=previews: _run(lambda: [f"{c.get('title')} (p{c.get('start_page')})"
                                                          for c in pdf_processor.detect_chapters(pv)], m)))
    # Interactions and dose review on made-up patients.
    for body in PATIENTS:
        p = patients.clean(body)
        drugs, missing = await webapp_api._patient_drugs(p)
        label = (f"{body['age']}{body['sex']}, {body['weight']} kg, Cr {body['cr']}"
                 f"{', pregnant' if body.get('pregnant') else ''}: "
                 + ", ".join(f"{d['name']} {d['dose']}" for d in body["drugs"])
                 + (f" (no label: {', '.join(missing)})" if missing else ""))
        if len(drugs) >= 2:
            items.append(("Interaction check", label,
                          lambda m, d=drugs: _run(lambda: interaction_ai.to_markdown(interaction_ai._check_interactions(d)[0]), m)))
        if drugs:
            items.append(("Patient dose review", label,
                          lambda m, p=p, d=drugs: _run(lambda: patients.dose_review(p, d, "English"), m)))
    return items


async def run() -> tuple[str, dict]:
    items = await _items()
    sem = asyncio.Semaphore(3)
    totals = {m: {"usd": 0.0, "n": 0, "seconds": 0.0} for m in MODELS}
    by_feature: dict[str, dict] = {}

    async def one(item):
        feature, label, runner = item
        async with sem:
            res = {}
            for m in MODELS:
                out, st = await runner(m)
                res[m] = {"out": _fmt(out), **st}
                totals[m]["usd"] += st["usd"]
                totals[m]["seconds"] += st["seconds"]
                totals[m]["n"] += 1
                f = by_feature.setdefault(feature, {mm: 0.0 for mm in MODELS})
                f[m] += st["usd"]
            logger.info("MODEL_TRIAL %s", json.dumps({"feature": feature, "input": label,
                                                      "results": {m: r["out"][:4000] for m, r in res.items()}},
                                                     ensure_ascii=False))
            return feature, label, res

    rows = await asyncio.gather(*[one(i) for i in items])
    spend = await asyncio.to_thread(cost_ledger.summarize_costs, 30)
    logger.info("MODEL_TRIAL_TOTALS %s", json.dumps({"totals": totals, "by_feature": by_feature}))
    return _report(rows, totals, by_feature, spend), totals


def _report(rows, totals, by_feature, spend) -> str:
    e = html.escape
    order = []
    for f, _, _ in rows:
        if f not in order:
            order.append(f)
    head = "".join(f"<th>{e(m)}</th>" for m in MODELS)
    summary = "".join(
        f"<tr><td>{e(f)}</td>{''.join(f'<td>${by_feature[f][m]:.4f}</td>' for m in MODELS)}</tr>" for f in order
    )
    real = sorted(((k, v) for k, v in spend.get("by_feature", {}).items() if k != "model_trial"), key=lambda kv: -kv[1])
    real_rows = "".join(f"<tr><td>{e(k)}</td><td>${v:.2f}</td></tr>" for k, v in real)
    sections = ""
    for f in order:
        body = ""
        for i, (ff, label, res) in enumerate([r for r in rows if r[0] == f], 1):
            cells = "".join(
                f"<td><pre>{e(r['out'])}</pre><small>${r['usd']:.4f} · {r['calls']} calls · "
                f"{r['in_tokens']} in / {r['out_tokens']} out · {r['seconds']} s</small></td>"
                for r in res.values()
            )
            body += f"<tr><td class=q><b>{i}.</b> {e(label)}</td>{cells}</tr>"
        sections += f"<h3>{e(f)}</h3><table><tr><th>Input</th>{head}</tr>{body}</table>"
    tot = " · ".join(f"{e(m)}: ${t['usd']:.3f}" for m, t in totals.items())
    return (
        "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
        "<title>Model trial</title><style>body{font:14px system-ui;margin:12px}"
        "table{border-collapse:collapse;margin-bottom:18px}td,th{border:1px solid #ccc;padding:8px;vertical-align:top}"
        "td.q{width:18%}pre{white-space:pre-wrap;font:13px system-ui;margin:0 0 6px}small{color:#666}</style>"
        f"<h2>Every main-model feature: {e(MODELS[0])} vs {e(MODELS[1])}</h2><p>Trial cost: {tot}</p>"
        f"<h3>Trial cost by feature</h3><table><tr><th>Feature</th>{head}</tr>{summary}</table>"
        f"<h3>Real spend, last 30 days, by feature</h3><table><tr><th>Feature</th><th>USD</th></tr>{real_rows}</table>"
        f"{sections}"
    )
