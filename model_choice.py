"""
Which Claude model a call uses, with a per-task override for the admin model
trial (/modeltrial). The override is a context variable, so it applies only
to the trial's own task and the threads it starts (asyncio.to_thread copies
the context): users' requests running at the same time are not affected.
"""

import contextlib
import contextvars

_override: contextvars.ContextVar[str | None] = contextvars.ContextVar("model_override", default=None)
_tally: contextvars.ContextVar[dict | None] = contextvars.ContextVar("model_tally", default=None)


def pick(default: str) -> str:
    """The model to call: the trial's override if one is set, else `default`."""
    return _override.get() or default


def trial_active() -> bool:
    return _tally.get() is not None


def note(usd: float, input_tokens: int, output_tokens: int) -> None:
    """Called for every Claude response logged (cost_ledger): adds it to the running trial's tally."""
    t = _tally.get()
    if t is not None:
        t["usd"] += usd
        t["calls"] += 1
        t["in_tokens"] += input_tokens
        t["out_tokens"] += output_tokens


def note_search(usd: float) -> None:
    """The same for the search service (Voyage), whose tokens aren't the model's."""
    t = _tally.get()
    if t is not None:
        t["usd"] += usd
        t["search_usd"] += usd


@contextlib.contextmanager
def using(model: str | None):
    """Run the block on `model` (None: each call's own default), counting what it cost."""
    tally = {"usd": 0.0, "calls": 0, "in_tokens": 0, "out_tokens": 0, "search_usd": 0.0}
    a, b = _override.set(model), _tally.set(tally)
    try:
        yield tally
    finally:
        _override.reset(a)
        _tally.reset(b)
