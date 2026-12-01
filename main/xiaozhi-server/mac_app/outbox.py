"""Watches the voice-box outbox (data/outbox.jsonl, written by `vibi say`, reminders, ...)."""
import asyncio
import time
import json
from pathlib import Path
from typing import Callable


RETRY_S = 20.0
MAX_AGE_S = 12 * 3600  # matches vibi_outbox.MAX_AGE_S: an old stuck "pending" row must not retrigger forever


def has_pending(path: Path) -> bool:
    return bool(pending_ids(path))


def pending_ids(path: Path) -> set:
    """Ids of the rows still waiting to be read out."""
    try:
        lines = Path(path).read_text().splitlines()
    except OSError:
        return set()
    now, ids = time.time(), set()
    for line in lines:
        try:
            row = json.loads(line)
            if row.get("status") == "pending" and now - row.get("ts", now) < MAX_AGE_S:
                ids.add(str(row.get("id") or row.get("ts")))
        except (ValueError, AttributeError):
            continue
    return ids


def skip_pending(path: Path) -> None:
    """Mark every pending row "skipped" so nothing reads it out later. Other lines are kept as they are."""
    path = Path(path)
    try:
        lines = path.read_text().splitlines()
        changed = False
        for i, line in enumerate(lines):
            try:
                row = json.loads(line)
                if row.get("status") != "pending":
                    continue
            except (ValueError, AttributeError):
                continue
            row["status"], changed = "skipped", True
            lines[i] = json.dumps(row)
        if changed:
            tmp = path.with_suffix(".skip.tmp")
            tmp.write_text("".join(line + "\n" for line in lines))
            tmp.replace(path)
    except OSError:
        pass


def take_notifications(data_dir: Path, max_age: float = 60.0) -> list:
    """Notifications other processes (vibi say, reminders) left for this app in data/mac_notify.jsonl; each is taken once."""
    queue, taken = Path(data_dir) / "mac_notify.jsonl", Path(data_dir) / "mac_notify.taken"
    try:
        queue.replace(taken)
        lines = taken.read_text().splitlines()
        taken.unlink()
    except OSError:
        return []
    now, rows = time.time(), []
    for line in lines:
        try:
            row = json.loads(line)
            if row["text"] and now - row["ts"] < max_age:
                rows.append(row)
        except (ValueError, KeyError, TypeError):
            continue
    return rows


async def watch(path: Path, on_pending: Callable[[], None], interval: float = 4.0, stop: asyncio.Event = None):
    """Call on_pending() each time the outbox goes from no pending rows to some, and again every RETRY_S while rows stay
    pending (a session that died, e.g. when the server restarted, must not leave them stuck)."""
    stop = stop or asyncio.Event()
    was = False
    last = 0.0
    while not stop.is_set():
        now = has_pending(path)
        if now and (not was or time.monotonic() - last >= RETRY_S):
            on_pending()
            last = time.monotonic()
        was = now
        try:
            await asyncio.wait_for(stop.wait(), interval)
        except asyncio.TimeoutError:
            pass
