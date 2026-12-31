"""
Cancelling a background job (webapp_api.start_job) midway.

A job's slow work runs in a worker thread (asyncio.to_thread), and a thread can't be stopped from outside. So each job
carries a flag, and the work looks at it between steps with check(): before every AI call, between pages, chapters and
files. A cancelled job therefore stops before it spends anything more; only the one AI call already under way finishes.

The flag is a context variable: asyncio.to_thread copies the context, so the thread sees its own job's flag. Outside a
job (the chat bot's own flows) there is no flag and check() does nothing.
"""
import contextvars
import threading

_flag: contextvars.ContextVar = contextvars.ContextVar("job_cancel_flag", default=None)


class JobCancelled(BaseException):
    """Not an Exception on purpose: the many "except Exception" around AI calls must not turn it into an ordinary failure."""


def bind(flag: threading.Event) -> None:
    """Called at the start of the job's own task: everything it runs from here on belongs to this flag."""
    _flag.set(flag)


def cancelled() -> bool:
    flag = _flag.get()
    return flag is not None and flag.is_set()


def check() -> None:
    if cancelled():
        raise JobCancelled()
