"""
Words that a book splits over two lines: pdfium marks the hyphen with U+FFFE, which showed as a box in quoted passages.
  1. halves are joined, a real hyphen stays, no mark is left;
  2. page texts, passages of an old index (every way of asking) and both searches are free of it.
Run: python test_split_words.py  (prints "SPLIT WORDS OK").
"""
import json
import os
import tempfile

STORE = tempfile.mkdtemp()
os.environ["STORAGE_DIR"] = STORE
for k in ("BOT_TOKEN", "TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY", "VOYAGE_API_KEY"):
    os.environ.setdefault(k, "1:test")

import numpy as np

import book_answer
import pdf_processor
import pdf_qa
import reader_tools
from config import VOYAGE_MODEL

M = "\ufffe"
join = pdf_processor.join_split_words
for raw, want in {
    f"outpa{M}tient treatment": "outpatient treatment", f"addi{M}tional": "additional", f"in{M}ter{M}val": "interval",
    f"long{M}term": "long-term", f"drug{M}resistant TB": "drug-resistant TB", f"Epstein{M}Barr": "Epstein-Barr",
    f"SARS{M}CoV-2": "SARS-CoV-2", f"TMP{M}SMX": "TMP-SMX", f"HLA{M}matched": "HLA-matched", f"PNEU{M}MONIA": "PNEUMONIA",
    f"10{M}15 mg": "10-15 mg", f"COVID{M}19": "COVID-19", f"{M}tional": "tional", f"addi{M}": "addi",
    f"dam{M}age and man{M}aged": "damage and managed", "no mark - here": "no mark - here", "": "",
}.items():
    assert join(raw) == want, (raw, join(raw), want)

# a real book: page texts, chunks
PDF = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sample", "cdc_sti_guidelines_2021.pdf")
import pypdfium2
raw = pypdfium2.PdfDocument(PDF)
assert any(M in raw[i].get_textpage().get_text_range() for i in range(3, 40)), "the sample no longer shows the problem"
pages = pdf_processor.fast_page_texts(PDF, 0, 40)
assert not any(M in p for p in pages) and "follow-up" in " ".join(pages)

# an index made before the fix
texts = [f"The cost exceeds outpa{M}tient care by a factor of 20.", "Nothing to see here.", f"Drug{M}resistant strains and long{M}term care."]
chunks = [{"text": t, "page": i + 1} for i, t in enumerate(texts)]
meta_path, vec_path = pdf_qa._index_paths("old1")
os.makedirs(os.path.dirname(meta_path), exist_ok=True)
pdf_qa._write_index_files(meta_path, vec_path, {"title": "T", "model": VOYAGE_MODEL, "chunks": chunks}, np.eye(3, 8, dtype=np.float32))
meta, vectors = pdf_qa.load_index("old1")
book = {"book_id": "old1", "title": "T"}
found = book_answer._search_book(meta, vectors, book, [vectors[0]], ["outpatient"], 3, 3)
got = pdf_qa._top_matches(meta, vectors, vectors[0], 3) + pdf_qa._force_include_pages(meta, [1, 3]) + found + [n for f in found for n in f["near"]]
assert got and not any(M in g["text"] for g in got)
assert any("outpatient care" in g["text"] for g in got) and any("Drug-resistant strains and long-term" in g["text"] for g in got)
assert [i for i, _ in book_answer.word_matches(meta["chunks"], "outpatient", 3)] == [0]

# search inside a book whose page texts were saved before the fix
reader_tools.page_texts = lambda *a: texts
hit = reader_tools.search("old1", "x.pdf", "outpatient")
assert hit["total"] == 1 and hit["results"][0]["page"] == 1 and M not in json.dumps(hit, ensure_ascii=False), hit
# a question saved before the fix
import ask_sessions
ask_sessions.append_turn(5, "topic-old-1", [book], "q", "Answer [1]", [{"n": 1, "page": 1, "text": texts[0]}])
turn = ask_sessions.get_topic(5, "topic-old-1")["turns"][0]
assert "outpatient care" in turn["sources"][0]["text"] and turn["sources"][0]["page"] == 1 and "Answer [1]" in turn.values()
print("SPLIT WORDS OK")
