"""The saved Vibi Tasks as a short block for the system prompt, so the model matches a request against them first.

Reads data/tasks.json of the voice note box (VOICE_BOX_DATA, else ~/esp/voice-note-box/data). A task's purpose comes from the
first line of its harness script's docstring when it has one. Missing or unreadable files give an empty block."""
import ast
import json
import os
from pathlib import Path

MARK = "\n\nSAVED VIBI TASKS."
MAX_TASKS = 60
MAX_LINE = 140


def _data_dir() -> Path:
    return Path(os.environ.get("VOICE_BOX_DATA") or Path.home() / "esp" / "voice-note-box" / "data")


def _purpose(data: Path, task: dict) -> str:
    for step in task.get("steps") or []:
        if step.get("action") == "harness" and step.get("name"):
            f = data / "harness" / Path(str(step["name"])).name
            try:
                doc = ast.get_docstring(ast.parse(f.read_text())) or ""
            except (OSError, SyntaxError, ValueError):
                doc = ""
            if doc:
                return doc.strip().splitlines()[0][:MAX_LINE]
    return ""


def block(data_dir=None) -> str:
    data = Path(data_dir) if data_dir else _data_dir()
    try:
        tasks = json.loads((data / "tasks.json").read_text()).get("tasks") or []
    except (OSError, ValueError, AttributeError):
        return ""
    lines = []
    for t in tasks[:MAX_TASKS]:
        if not isinstance(t, dict) or not t.get("enabled", True) or not t.get("name"):
            continue
        why = _purpose(data, t)
        lines.append(f"- {t['name']}" + (f": {why}" if why else ""))
    if not lines:
        return ""
    return (MARK + " Before any other tool, decide whether the request is, or clearly matches, one of these "
            "(by name or by what it does). If it does, call run_task with that exact name, passing the rest of the request "
            "(a link, a topic) as input; never do it by driving the browser or computer use. Pick the single best match; "
            "only if none fits, use your other tools.\n" + "\n".join(lines))
