"""
AI-generated multiple-choice quiz for the Book Shelf mini app: the user
picks which chapters to draw from, a difficulty level, and how many
questions (up to 30), and Claude returns STRUCTURED JSON so the mini app
can render an interactive quiz (pick an answer, see immediately whether
it's right, read the explanation) rather than a wall of free text like
chapter_ai.quiz_chapter's chat-based version produces.

Validation follows the same strict pattern as pdf_processor.detect_chapters:
Claude's JSON is checked field-by-field before use, since a malformed or
out-of-range entry here would otherwise surface as a confusing crash deep
in the frontend instead of a clear "couldn't generate the quiz" message.
"""

import json
import logging
import re

import cost_ledger
import job_cancel
from config import QUIZ_MODEL
from model_choice import pick
from pdf_processor import client  # reuse the shared Anthropic client instance
from chapter_ai import extract_text_for_page_range, ChapterAIError, MAX_CHARS_PER_CHAPTER

logger = logging.getLogger(__name__)

MAX_QUESTIONS = 30
VALID_DIFFICULTIES = {"easy", "medium", "difficult"}

# Total text budget across ALL selected chapters combined, regardless of how
# many are picked -- keeps "select every chapter of a 1500-page book" from
# turning into one enormous prompt. Split evenly across the selected
# chapters below.
MAX_TOTAL_QUIZ_CONTEXT_CHARS = 100_000

_DIFFICULTY_GUIDANCE = {
    "easy": "Focus on definitions, basic facts, and recall -- straightforward, unambiguous questions with "
            "clearly wrong distractors.",
    "medium": "Mix recall with applied understanding -- some questions should require connecting two related "
              "facts, not just recalling one in isolation.",
    "difficult": "Favor clinical application and distinguishing between similar/confusable concepts -- wrong "
                 "options should be genuinely plausible distractors, not obviously wrong.",
}


class QuizError(Exception):
    pass


def generate_quiz(
    book_title: str, pdf_path: str, chapters: list[dict], difficulty: str, num_questions: int, language: str = "English"
) -> list[dict]:
    """
    Synchronous -- run via asyncio.to_thread from an async handler.

    chapters: the SELECTED subset of the book's {"title","start_page","end_page"}
    entries (see library.set_chapters) to draw questions from.

    Returns a list of:
        {"question": str, "options": [str, str, str, str], "correct_index": int, "explanation": str}
    """
    if difficulty not in VALID_DIFFICULTIES:
        raise QuizError(f"Invalid difficulty '{difficulty}' -- must be one of {sorted(VALID_DIFFICULTIES)}.")
    if not isinstance(num_questions, int) or isinstance(num_questions, bool) or not (1 <= num_questions <= MAX_QUESTIONS):
        raise QuizError(f"Number of questions must be a whole number between 1 and {MAX_QUESTIONS}.")
    if not chapters:
        raise QuizError("Select at least one chapter to quiz from.")

    parts = []
    remaining = MAX_TOTAL_QUIZ_CONTEXT_CHARS
    per_chapter_budget = max(2000, MAX_TOTAL_QUIZ_CONTEXT_CHARS // len(chapters))
    for chapter in chapters:
        if remaining <= 0:
            break
        budget = min(per_chapter_budget, remaining, MAX_CHARS_PER_CHAPTER)
        try:
            text, _truncated = extract_text_for_page_range(
                pdf_path, chapter["start_page"], chapter["end_page"], max_chars=budget
            )
        except ChapterAIError as e:
            logger.warning("Skipping chapter '%s' in quiz generation: %s", chapter["title"], e)
            continue
        parts.append(f"[Chapter: {chapter['title']}]\n{text}")
        remaining -= len(text)

    if not parts:
        raise QuizError("Couldn't extract readable text from the selected chapters.")

    context = "\n\n".join(parts)
    difficulty_guidance = _DIFFICULTY_GUIDANCE[difficulty]

    system_prompt = (
        f"You are writing a {difficulty}-difficulty multiple-choice quiz for a medical student, covering the "
        f"book '{book_title}', based ONLY on the excerpts provided below -- do not introduce outside facts. "
        f"{difficulty_guidance} "
        f"Write EXACTLY {num_questions} questions. "
        "Respond with ONLY a JSON array, no markdown fences, no preamble. Format: "
        '[{"question": "...", "options": ["...", "...", "...", "..."], "correct_index": 0, '
        '"explanation": "..."}, ...] '
        "options must have exactly 4 entries, correct_index is a 0-based index into options, and explanation "
        "is a one-sentence justification referencing the source material. "
        f"Write the question, options, and explanation text in {language}."
    )

    job_cancel.check()
    try:
        response = client.messages.create(
            model=pick(QUIZ_MODEL),
            # Sonnet 5 thinks by default when this is omitted, and thinking
            # tokens count against max_tokens -- which is sized for the answer.
            thinking={"type": "disabled"},
            max_tokens=min(300 * num_questions + 500, 8000),
            system=system_prompt,
            messages=[{"role": "user", "content": context}],
        )
    except Exception as e:
        logger.warning("AI request failed: %s", e)
        raise QuizError("The AI service didn't respond properly. Please try again in a moment.")

    try:
        cost_ledger.record_claude_response("quiz", response)
    except Exception:
        logger.exception("Cost ledger logging failed (non-fatal)")

    raw = "".join(block.text for block in response.content if block.type == "text").strip()
    raw = re.sub(r"^```json|```$", "", raw.strip(), flags=re.MULTILINE).strip()

    try:
        questions = json.loads(raw)
    except json.JSONDecodeError as e:
        logger.warning("Unparseable AI reply: %s; raw=%r", e, raw[:500])
        raise QuizError("The AI's reply came back in an unreadable format. Please try again.")

    if not isinstance(questions, list) or not questions:
        raise QuizError("The AI returned no questions.")

    # A single malformed entry used to reject the whole quiz (and, before
    # refunds, cost the user a quiz). Bad entries are now skipped; the quiz
    # only fails if fewer than half of the requested questions survive.
    validated = []
    for q in questions:
        if not isinstance(q, dict) or "question" not in q or "correct_index" not in q:
            continue
        options = q.get("options")
        if not isinstance(options, list) or len(options) != 4:
            continue
        ci = q["correct_index"]
        if isinstance(ci, bool) or not isinstance(ci, int) or not (0 <= ci < 4):
            continue
        validated.append(
            {
                "question": str(q["question"]),
                "options": [str(o) for o in options],
                "correct_index": ci,
                "explanation": str(q.get("explanation", "")),
            }
        )
    if len(validated) < max(1, (num_questions + 1) // 2):
        logger.warning("Quiz had only %d valid of %d returned questions", len(validated), len(questions))
        raise QuizError("The AI's quiz came back malformed. Please try again.")

    return validated
