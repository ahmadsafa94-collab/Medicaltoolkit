"""
Answers from books, the thorough way (book_answer.py) and its test set (answer_trial.py). Claude and Voyage are played
here: no keys, nothing is sent.
  1. the passages with the question's own words are found, whole words only, in a big book too, quickly;
  2. excerpts: neighbours are joined per page without the shared piece, one page each, best first;
  3. only cited sources are listed, numbered from 1; named pages always come along;
  4. "not found" only after a second search with other words; a search service that is down doesn't lose the answer;
  5. switched off, both ways of asking work as before;
  6. every fact of the 50 questions stands on its page, and the trial counts what is missed and what it cost.
Run: python test_book_answer.py  (prints "BOOK ANSWER OK").
"""
import asyncio
import os
import re
import tempfile
import time
import types

os.environ.setdefault("STORAGE_DIR", tempfile.mkdtemp())
for k in ("BOT_TOKEN", "TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY", "VOYAGE_API_KEY"):
    os.environ.setdefault(k, "1:test")

import numpy as np

import answer_trial
import book_answer as ba
import config
import cost_ledger
import pdf_qa

PAGES = pdf_qa.extract_full_page_text(os.path.join(os.path.dirname(os.path.abspath(__file__)), "sample", "cdc_sti_guidelines_2021.pdf"))
CHUNKS = pdf_qa.build_chunks(PAGES)
BOOK = {"book_id": "b1", "title": "Guide"}
DIM = 256


def vec(text):
    """A crude stand-in for "meaning": the words, hashed."""
    v = np.zeros(DIM, dtype=np.float32)
    for w in re.findall(r"[a-z]{4,}", text.lower()):
        v[sum(ord(c) * (i + 7) for i, c in enumerate(w)) % DIM] += 1
    n = np.linalg.norm(v)
    return v / n if n else v


VECTORS = np.stack([vec(c["text"]) for c in CHUNKS])
INDEXES = {"b1": ({"title": "Guide", "model": config.VOYAGE_MODEL, "chunks": CHUNKS}, VECTORS)}
seen = {"prompts": [], "queries": [], "reranked": []}
replies = []


async def fake_embed(texts, input_type, on_batch=None):
    seen["queries"].append(list(texts))
    cost_ledger.record_voyage_tokens("query_embedding", 1000)
    return [vec(t) for t in texts]


async def fake_rerank(query, candidates, top_k):
    seen["reranked"].append((query, len(candidates)))
    words = set(re.findall(r"[a-z0-9]{3,}", query.lower()))
    return sorted(candidates, key=lambda c: -len(words & set(re.findall(r"[a-z0-9]{3,}", c["text"].lower()))))[:top_k]


def fake_create(**kw):
    seen["prompts"].append(kw)
    text = replies.pop(0) if replies else "It is there [2]. And more [5, 2]."
    return types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text=text)], model="claude-haiku-5-5",
                                 usage=types.SimpleNamespace(input_tokens=1000, output_tokens=100))


pdf_qa.embed_texts, pdf_qa.rerank = fake_embed, fake_rerank
pdf_qa.claude_client = types.SimpleNamespace(messages=types.SimpleNamespace(create=fake_create))
pdf_qa.load_index = lambda bid: INDEXES.get(bid)


def ask(q, history=(), books=None, **kw):
    for k in seen:
        seen[k].clear()
    return asyncio.run(pdf_qa.answer_question_multi(books or [BOOK], q, history=list(history), thorough=True, **kw))


def check_words():
    ch = [{"text": t, "page": i} for i, t in enumerate(
        ["Give 2.4 million units", "Dose 2 g once", "Rapid PIDs rise", "cupid spider", "Therapy for lesions", "PID needs care"], 1)]
    pages = lambda q: {ch[i]["page"] for i, _ in ba.word_matches(ch, q, 9)}
    assert pages("2.4") == {1} and pages("dose 2") == {2} and pages("PID") == {3, 6}
    assert pages("therapies") == {5} and pages("lesion") == {5}
    assert pages("what is the best of these?") == set() == pages("") and ba.word_matches([], "x", 3) == []
    top = lambda q, n=20: {CHUNKS[i]["page"] for i, _ in ba.word_matches(CHUNKS, q, n)}
    assert 37 in top("foscarnet dose") and 88 in top("boric acid 600 mg", 5) and 129 in top("crusted scabies ivermectin", 5)
    big = CHUNKS * 25   # 18,000 passages, more than the biggest book
    t = time.time()
    assert ba.word_matches(big, "treatment of syphilis in pregnancy with penicillin allergy", 20)
    assert time.time() - t < 6, time.time() - t


def check_excerpts():
    text = " ".join(f"word{i}" for i in range(700))
    ch = pdf_qa.build_chunks([text, "Page two starts here.", "Page three."])
    n1 = sum(c["page"] == 1 for c in ch)
    assert n1 > 3
    whole = ba.excerpts([ba._passage(ch, i, BOOK, 1) for i in range(n1)], 0)
    assert len(whole) == 1 and whole[0]["text"] == text, "joined again without a gap or a repeat"
    ex = ba.excerpts([ba._passage(ch, n1 - 1, BOOK, 1), ba._passage(ch, 0, BOOK, 1)], 1)
    assert [e["page"] for e in ex] == [1, 2, 1] and ex[1]["text"] == "Page two starts here."
    assert ex[0]["shown"] == ch[n1 - 1]["text"] and ch[n1 - 2]["text"][:200] in ex[0]["text"]
    # a page brought along as a neighbour, then picked itself: once, as picked
    ex = ba.excerpts([ba._passage(ch, n1, BOOK, 1), ba._passage(ch, n1 + 1, BOOK, 1)], 1)
    assert [e["page"] for e in ex] == [1, 2, 3]
    web = [{"text": "a", "page": None, "title": "PubMed: x", "url": "https://x/1", "book_id": "web:p"},
           {"text": "b", "page": None, "title": "PubMed: y", "url": "https://x/2", "book_id": "web:p"}]
    assert [e["url"] for e in ba.excerpts(web, 8)] == ["https://x/1", "https://x/2"]


def check_citations():
    items = [{"page": n, "shown": f"t{n}", "book_id": "b1", "title": "G"} for n in range(1, 13)]
    text, src = ba.cited_only("A [7]. B [2, 7]; C [12][2]. Array [99] and [0]. [see text]", items)
    assert text == "A [1]. B [2][1]; C [3][2]. Array [99] and [0]. [see text]"
    assert [(s["n"], s["page"]) for s in src] == [(1, 7), (2, 2), (3, 12)]
    assert ba.cited_only("Nothing about that.", items) == ("Nothing about that.", [])


def check_answer():
    r = ask("What is the dose of foscarnet for acyclovir-resistant herpes?")
    p = seen["prompts"][0]
    assert r["searches"] == 1 and len(seen["prompts"]) == 1 and [s["n"] for s in r["sources"]] == [1, 2]
    assert r["answer"] == "It is there [1]. And more [2][1]." and "40–80 mg/kg" in p["system"]
    assert p["thinking"] == {"type": "disabled"} and "SEARCH:" in p["system"]
    n = len(re.findall(r"^\[\d+\] \(Book", p["system"], re.M))
    assert seen["reranked"][0][1] > 40 and n >= 6, (seen["reranked"], n)
    # a follow-up is searched with the last question folded in; the turns go along
    ask("and in pregnancy?", history=[{"question": "Chlamydia treatment?", "answer": "Doxycycline [1]."}])
    assert seen["queries"][0] == ["and in pregnancy?", "Chlamydia treatment? and in pregnancy?"]
    assert len(seen["prompts"][0]["messages"]) == 3
    ask("What is on page 88?")
    assert "[1] (Book: \"Guide\", page 88)" in seen["prompts"][0]["system"] or "page 88)" in seen["prompts"][0]["system"].split("EXCERPTS")[1][:9000]


def check_second_search():
    replies[:] = ["SEARCH: boric acid; recurrent bacterial vaginosis; \"suppressive gel\"", "Boric acid 600 mg [1]."]
    r = ask("The smell keeps returning after every course, what now?")
    assert r["searches"] == 2 and r["answer"] == "Boric acid 600 mg [1]." and len(r["sources"]) == 1
    assert seen["queries"][1] == ["boric acid", "recurrent bacterial vaginosis", "suppressive gel"]
    assert "boric acid 600 mg" in seen["prompts"][1]["system"] and "SEARCH:" not in seen["prompts"][1]["system"]
    replies[:] = ["**SEARCH:** knee ligament", "The book doesn't cover this."]
    r = ask("How is a torn ACL repaired?")
    assert r["answer"] == "The book doesn't cover this." and r["sources"] == []
    # the search service goes down in between: answered from the first search
    replies[:] = ["SEARCH: x1; x2", "Part of it [1]."]
    real, calls = pdf_qa.embed_texts, []

    async def once(*a, **k):
        calls.append(1)
        if len(calls) > 1:
            raise RuntimeError("down")
        return await real(*a, **k)
    pdf_qa.embed_texts = once
    try:
        assert ask("Something")["answer"] == "Part of it [1]."
    finally:
        pdf_qa.embed_texts = real
    # the model explains itself before it asks for the search (seen on the server, 25 Dec 2026): still a search
    replies[:] = ["The excerpts are incomplete, so I need one more search.\n\nSEARCH: gentamicin; azithromycin", "Gentamicin 240 mg [1].\nSEARCH: x"]
    r = ask("Dose?")
    assert r["searches"] == 2 and r["answer"] == "Gentamicin 240 mg [1]."
    # an answer that merely mentions searching is an answer
    replies[:] = ["Search: the skin for lesions [1]."]
    assert ask("Dose?")["searches"] == 1


def check_several_and_web():
    INDEXES["b2"] = ({"title": "Other", "model": config.VOYAGE_MODEL, "chunks": CHUNKS[100:300]}, VECTORS[100:300])
    books = [BOOK, {"book_id": "b2", "title": "Other"}, {"book_id": "gone", "title": "Gone"}]
    r = ask("syphilis penicillin dose", books=books)
    assert r["skipped"] == ["Gone"] and "\"Gone\"" not in seen["prompts"][0]["system"]
    assert seen["reranked"][0][1] <= ba.JUDGED_MAX

    async def web(q):
        return [{"text": "Trial of syphilis penicillin dose", "page": None, "title": "PubMed: T", "url": "https://p/1", "book_id": "web:p"}], ["Blocked"]
    replies[:] = ["See [1]."]
    r = ask("syphilis penicillin dose", books=[BOOK], web_fetch=web)
    assert "Blocked" in r["skipped"] and "websites: PubMed" in seen["prompts"][0]["system"]
    for bad in ([{"book_id": "gone", "title": "Gone"}],):
        try:
            ask("x y", books=bad)
        except pdf_qa.IndexingError as e:
            assert "couldn't be searched" in str(e)
        else:
            raise AssertionError("no error")


def check_switch():
    assert pdf_qa.ASK_THOROUGH is True, "the thorough way is what everyone gets"
    assert "searches" in asyncio.run(pdf_qa.answer_question("b1", "syphilis dose")), "without saying which"
    for thorough, most in ((False, 6), (True, 40)):
        seen["prompts"].clear()
        r = asyncio.run(pdf_qa.answer_question("b1", "syphilis dose", title="My title", thorough=thorough))
        n = len(re.findall(r"^\[\d+\] \(", seen["prompts"][0]["system"], re.M))
        assert n <= most and "My title" in seen["prompts"][0]["system"] and (n == 6 or thorough)
        assert ("searches" in r) == thorough
    try:
        asyncio.run(pdf_qa.answer_question("gone", "x", thorough=True))
    except pdf_qa.IndexingError as e:
        assert "hasn't been indexed" in str(e)


def check_trial():
    for q, pages, facts in answer_trial.QUESTIONS:
        lost = answer_trial.missed(facts, " ".join(PAGES[p - 1] for p in pages))
        assert not lost, (q, lost)
    assert len(answer_trial.QUESTIONS) == 50 and sum(1 for q in answer_trial.QUESTIONS if not q[1]) == 5
    assert answer_trial._NOT_THERE.search("The excerpts don’t contain anything on this.")
    INDEXES[answer_trial.BOOK_ID] = INDEXES["b1"]
    out = asyncio.run(answer_trial.run())["totals"]
    t = out["thorough"]
    assert t["questions"] == 50 and t["errors"] == 0 and t["found"] == 0 and t["facts"] == out["ask tab, before"]["facts"]
    # 1000 tokens in, 100 out of the model + 1000 of search
    assert abs(t["usd_per_question"] - (0.00015 + 0.00012)) < 1e-9, t
    assert t["search_usd_per_question"] == 0.00012
    assert {e["feature"] for e in cost_ledger._load()} >= {"model_trial"} if hasattr(cost_ledger, "_load") else True
    assert asyncio.run(answer_trial.run_once()) is False, "never outside the server"


def check_deep_trial():
    """Questions from big books: written, answered every way, marked; a question that can't be used is left out."""
    real, real_others = pdf_qa.claude_client.messages.create, answer_trial._others
    wrote = []

    def create(**kw):
        def say(t):
            replies.insert(0, t)
            return real(**kw)
        if kw["system"] == answer_trial._WRITE:
            wrote.append(kw)
            return say('{"usable": false}' if len(wrote) == 1 else 'Here: {"usable": true, "question": "Dose of X?", "facts": ["a", "b", "c"]}')
        if kw["system"] == answer_trial._MARK:
            return say('{"stated": [1, 3, 9]}')
        return real(**kw)
    pdf_qa.claude_client.messages.create = create
    answer_trial._others = lambda n=4: [BOOK]
    try:
        out = asyncio.run(answer_trial.run_deep())
    finally:
        pdf_qa.claude_client.messages.create, answer_trial._others = real, real_others
    t = out["totals"]["thorough"]
    n = answer_trial.PER_BOOK
    assert len(wrote) == n and len(out["set"]) == n - 1 and "(Page " in wrote[0]["messages"][0]["content"]
    assert (t["questions"], t["facts"], t["found"], t["errors"]) == (n - 1, 3 * (n - 1), 2 * (n - 1), 0), t
    assert abs(t["usd_per_question"] - (0.00015 + 0.00012)) < 1e-9, "writing and marking aren't counted with the answers"


if __name__ == "__main__":
    for f in (check_words, check_excerpts, check_citations, check_answer, check_second_search, check_several_and_web,
              check_switch, check_trial, check_deep_trial):
        f()
    print("BOOK ANSWER OK")
