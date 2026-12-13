"""Chat threads: a reply sits under the conversation it answers.

A reply sent from the Chat tab is text starting "Replying to <who> (<time>):", then the quoted lines ("> ..."), then
what the user typed. The original is the received row from <who> whose text holds the quote. Replies to a reply stay in
the same thread. The original heads the thread, its replies and their answers follow in time order, and the thread sits
where its newest message is. Grok rows also say how the webhook call for their request went.
"""
import json
import re
import uuid
from pathlib import Path

REPLY = re.compile(r"Replying to (Claude|Grok|Gemini|Vibi|Pi|Cursor) \(([^)\n]*)\):\n((?:>[^\n]*\n)+)([\s\S]*)")
SOURCES = {"Claude": "Claude", "Grok": "Grok Bot", "Gemini": "Gemini", "Vibi": "Vibi", "Pi": "Pi", "Cursor": "Cursor"}
WEBHOOK_LOG = "grok/webhook.jsonl"
EARLIER = "Earlier in this chat (context only, oldest first):"  # added for the recipient; not part of what was typed
TAIL = re.compile(r"\n(?:reason: |Webhook nudge |" + re.escape(EARLIER) + ")")
EARLIER_LIMIT, EARLIER_EACH, EARLIER_BEFORE = 3000, 500, 6


def _flat(text) -> str:
    return " ".join(str(text or "").split())


def parse_reply(body: str):
    """(who, time, quoted text, what the user typed), or None when `body` is not a reply."""
    m = REPLY.search(body or "")
    if not m:
        return None
    quote = _flat("\n".join(line[1:] for line in m[3].splitlines())).rstrip("…")
    said = TAIL.split(m[4])[0].strip()
    return m[1], m[2], quote, said


def _parent(rows, reply, child, flat=None):
    """`flat` (id(row) -> flattened body) is an optional cache: link() asks about every reply, and flattening every
    candidate body each time made a long chat take seconds."""
    who, when, quote, _ = reply
    if not quote:
        return None
    flat = {} if flat is None else flat

    def text(r):
        k = id(r)
        if k not in flat:
            flat[k] = _flat(r.get("body"))
        return flat[k]

    found = [r for r in rows
             if r is not child and r.get("direction") == "to" and r.get("source") == SOURCES[who]
             and (r.get("ts") or 0) <= (child.get("ts") or 0) and quote in text(r)]
    return max(found, key=lambda r: (r.get("time") == when, r.get("ts") or 0), default=None)


def link(rows: list) -> list:
    """Copies of `rows` where every message of a thread has "thread" (the original's id); replies and their answers also
    have "nest", and a typed reply has "said" (its text without the quote)."""
    rows = [dict(r) for r in rows]
    parents, answered, flat, pool = {}, {}, {}, {}
    for r in rows:  # only a message to Vibi from the quoted source can be the parent: index those once
        if r.get("direction") == "to":
            pool.setdefault(r.get("source"), []).append(r)
    for i, r in enumerate(rows):
        reply = parse_reply(r.get("body"))
        if not reply:
            continue
        parent = _parent(pool.get(SOURCES[reply[0]], []), reply, r, flat)
        if parent is None:
            continue
        parents[i] = parent
        r["said"] = reply[3]
        if r.get("pair_id"):
            answered[r["pair_id"]] = i
    index = {id(r): i for i, r in enumerate(rows)}
    for i, r in enumerate(rows):  # the answer to a reply belongs under it
        asked = answered.get(r.get("pair_id"))
        if i not in parents and asked is not None:
            parents[i] = rows[asked]
    groups = {}  # rows carrying the same thread id sit together, under the oldest of them
    for i, r in enumerate(rows):
        if r.get("thread_id"):
            groups.setdefault(r["thread_id"], []).append(i)
    for members in groups.values():
        members.sort(key=lambda i: (rows[i].get("ts") or 0, rows[i].get("direction") != "from"))
        for i in members[1:]:
            if i not in parents:
                parents[i] = rows[members[0]]
    for i in parents:
        node, seen = rows[i], set()
        while index[id(node)] in parents and id(node) not in seen:
            seen.add(id(node))
            node = parents[index[id(node)]]
        rows[i].update(thread=str(node.get("id")), nest=True)
        node["thread"] = str(node.get("id"))
    return rows


def thread_id_for(rows: list, text: str, now: float) -> str:
    """The thread id of the conversation `text` replies to; a new one when it starts a conversation or the original has none."""
    reply = parse_reply(text)
    parent = reply and _parent(rows, reply, {"ts": now})
    if parent:
        same = [parent] + [r for r in rows if parent.get("thread") and r.get("thread") == parent.get("thread")]
        for r in same:
            if r.get("thread_id"):
                return r["thread_id"]
    return "t-" + uuid.uuid4().hex[:8]


def latest_thread_id(rows: list, within: float = 12 * 3600) -> str:
    """The thread id of the newest message that has one, when it is at most `within` seconds older than the newest row
    of the chat; "" otherwise (a typed message then starts a new thread)."""
    newest = max((r.get("ts") or 0 for r in rows), default=0)
    tagged = [r for r in rows if r.get("thread_id")]
    last = max(tagged, key=lambda r: r.get("ts") or 0, default=None)
    return last["thread_id"] if last and (last.get("ts") or 0) >= newest - within else ""


def earlier(rows: list, text: str, now: float) -> str:
    """What the recipient of the reply `text` should know of the chat before it: the thread it answers, and the last
    messages of that conversation before the thread began. "" when `text` is not a reply to a message in `rows`."""
    reply = parse_reply(text)
    parent = reply and _parent(rows, reply, {"ts": now})
    if not parent:
        return ""
    thread = parent.get("thread") or str(parent.get("id"))
    before = sorted((r for r in rows if r.get("type") == parent.get("type") and r.get("thread") != thread
                     and (r.get("ts") or 0) <= (parent.get("ts") or 0) and r is not parent),
                    key=lambda r: r.get("ts") or 0)[-EARLIER_BEFORE:]
    same = [r for r in rows if r is parent or r.get("thread") == thread]
    lines, size = [], 0
    for r in sorted(before + same, key=lambda r: r.get("ts") or 0, reverse=True):  # the newest are kept
        said = r.get("said")
        if said is None:
            said = TAIL.split(str(r.get("body") or ""))[0]
            if r.get("source") == "Grok Bot" and r.get("direction") == "from":
                said = re.sub(r"^(?:task|transcribe|run_task|handoff)\n", "", said)
        said = _flat(said)
        if not said:
            continue
        who = "You" if r.get("direction") == "from" else r.get("source")
        line = f"[{r.get('time')}] {who}: {said if len(said) <= EARLIER_EACH else said[:EARLIER_EACH] + '…'}"
        size += len(line) + 1
        if size > EARLIER_LIMIT:
            break
        lines.append(line)
    return "\n".join([EARLIER] + lines[::-1]) if lines else ""


def arrange(shown: list, everything: list) -> list:
    """`shown` (a filtered part of `everything`, newest first) with each thread kept together, newest first: its original
    is pulled in even when a filter left it out."""
    roots = {str(r.get("id")): r for r in everything if r.get("thread") and not r.get("nest")}
    groups = {}
    for n, r in enumerate(shown):
        groups.setdefault(r.get("thread") or f"\0{n}", []).append(r)
    out = []
    for key, members in sorted(groups.items(), key=lambda g: -max(r.get("ts") or 0 for r in g[1])):
        if key in roots:
            replies = sorted((r for r in members if r.get("nest")),
                             key=lambda r: (r.get("ts") or 0, r.get("direction") != "from"))
            # newest first, so the original goes last: the Chat tab draws the list bottom up
            members = replies[::-1] + [roots[key]]
        out.extend(members)
    return out


def webhook_logs(data_dir: Path) -> dict:
    """{request id: "Grok webhook: <result> at <time>"} from the newest log line of each."""
    logs = {}
    try:
        lines = (Path(data_dir) / WEBHOOK_LOG).read_text(encoding="utf-8").splitlines()
    except OSError:
        return logs
    for line in lines:
        try:
            row = json.loads(line)
            logs[str(row["id"])] = f"Grok webhook: {row['result']} at {str(row['ts'])[11:19]}"
        except (ValueError, KeyError, TypeError):
            continue
    return logs
