"""Exact-name routing of saved Vibi Tasks: a request that starts with a saved Task's name runs that Task directly,
so a model that would rather answer in prose (or says it cannot open a link) is never asked to choose.

The longest enabled name that the text starts with (on a word boundary, optionally after "run"/"please") wins; the
rest of the text becomes the task input. No match gives None and the turn goes to the LLM as before."""
import json
import re
from core.utils import task_catalog

_LEAD = re.compile(r"^(?:(?:please|hey vibi|run|start)\s+)+", re.I)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", s.lower())).strip()


def match(text, data_dir=None):
    """(task name, input) for text that starts with an enabled saved task name, else None."""
    if not isinstance(text, str) or not text.strip():
        return None
    data = task_catalog.Path(data_dir) if data_dir else task_catalog._data_dir()
    try:
        tasks = json.loads((data / "tasks.json").read_text())
        tasks = tasks.get("tasks") if isinstance(tasks, dict) else tasks
    except (OSError, ValueError, AttributeError):
        return None
    body = _LEAD.sub("", text.strip())
    words = body.split()
    best = None
    for t in tasks or []:
        if not isinstance(t, dict) or not t.get("enabled", True) or not t.get("name"):
            continue
        n = _norm(t["name"]).split()
        if n and [_norm(w) for w in words[: len(n)]] == n and (best is None or len(n) > best[0]):
            best = (len(n), t["name"], " ".join(words[len(n):]).strip())
    return (best[1], best[2]) if best else None
