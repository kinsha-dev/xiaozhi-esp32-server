"""Vibi Ctrl data layer (no UI): history lists, component status, restart, rerun. Pure functions over data/ files."""
import base64
import binascii
import fcntl
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

from mac_app import ctrl_threads
from mac_app import ctrl_voice

LABELS = {"server": "com.voicebox.server", "whisper": "com.voicebox.whisper", "macapp": "com.voicebox.macapp"}
ERR_LINE = re.compile(r"(ERROR|Traceback|Exception|CRITICAL|Error:)")
SECRET = re.compile(r"(sk-[A-Za-z0-9_-]{12,}|[A-Za-z0-9_-]{32,}|(?:password|token|key)\s*[=:]\s*\S+)", re.I)


def _jsonl(path: Path):
    try:
        for line in path.read_text().splitlines():
            try:
                yield json.loads(line)
            except ValueError:
                continue
    except OSError:
        return


def _epoch(v) -> float:
    if isinstance(v, (int, float)):
        return float(v)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(str(v), fmt).timestamp()
        except ValueError:
            continue
    return 0.0


def _row(id_, ts, title, status="ok", detail="", risky=False, rerun=None, source=""):
    t = _epoch(ts)
    return {"id": id_, "ts": t, "time": datetime.fromtimestamp(t).strftime("%b %d %H:%M") if t else "?", "title": title,
            "status": status, "detail": detail, "risky": risky, "rerun": rerun, "source": source}


CONVERSATION_TYPES = ("claude", "grok", "gemini", "pi", "cursor", "siri", "computer", "vibi", "todo")
_SOURCE_TYPES = {"Claude": "claude", "Grok Bot": "grok", "Gemini": "gemini", "Pi": "pi", "Cursor": "cursor", "Cursor CLI": "cursor", "Siri": "siri", "Vibi": "vibi", "Todo": "todo",
                 "WhatsApp": "whatsapp", "Mail digest": "mail", "Ticker": "alerts"}


def message_type(row: dict) -> str:
    """The Chat tab's type filter value for one board row."""
    source, channel = str(row.get("source") or ""), str(row.get("channel") or "")
    if channel == "action":
        return str(row.get("type") or "vibi")
    if channel == "computer-use":
        return "computer"
    if channel == "job-hunt":
        return "jobs"
    if source.startswith("Notifications"):
        return "notifications"
    return _SOURCE_TYPES.get(source, "other")


def _has_direction(row: dict, direction: str) -> bool:
    # a Gemini / Todo "Q: ... A: ..." row is both what was asked and the answer
    both = (row.get("source") in ("Gemini", "Todo") and str(row.get("body")).startswith("Q: ")) or (
        row.get("source") == "Siri" and str(row.get("body")).startswith("You: ")) or (
        row.get("channel") == "typed" and str(row.get("body")).startswith("You: "))
    return row.get("direction") == direction or both


def messages(data_dir: Path, limit: int = 300, hours: float = 48, type: str = "all", direction: str = "all",
             input: str = "all", action: str = "recognized") -> list:
    """Every conversation with outside apps (Grok Bot, Claude, phone apps, WhatsApp, job hunt), newest first, each with a
    category and a type. Only the last `hours` hours (0 = everything), filtered before the limit by `type` (a
    message_type value, "conversation", "actions" = rows with actions, "commands" = rows with one, or "all"), `direction` ("to" Vibi, "from" you, or
    "all"), `input` ("voice", "typed" or "all") and `action` ("recognized" leaves out unrecognized voice turns,
    "unrecognized" shows only those, "all" both). Voice and typed turns, spoken replies, actions and announcements are
    merged in (ctrl_voice). Read through the voice box repo's message_board module, found next to the data dir."""
    import importlib.util

    mod_path = Path(os.environ.get("VIBI_MESSAGE_BOARD") or Path(data_dir).parent / "server" / "message_board.py")
    if not mod_path.exists():
        return []
    spec = importlib.util.spec_from_file_location("vibi_message_board", mod_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    rows = ctrl_voice.merge(Path(data_dir), mod.messages(Path(data_dir)))
    from mac_app import ctrl_items  # notes, reminders and todos are entries of the same timeline
    rows = [{**r, "type": message_type(r)} for r in rows] + ctrl_items.rows(Path(data_dir))
    rows.sort(key=lambda r: -(r.get("ts") or 0))
    if hours and hours > 0 and type != "note":  # picking Notes shows them all; open todos never age out
        cutoff = time.time() - hours * 3600
        rows = [r for r in rows if (r.get("ts") or 0) >= cutoff
                or (r.get("channel") == "todo" and (r.get("item") or {}).get("done") is False)]
    rows = ctrl_threads.link(rows)
    everything = rows
    if type in ("actions", "commands"):
        rows = [r for r in rows if r.get(type if type == "actions" else "command")]
    elif type == "conversation":
        rows = [r for r in rows if r["type"] in CONVERSATION_TYPES and r.get("channel") != "action" and not r.get("item")]
    elif type != "all":
        rows = [r for r in rows if r["type"] == type]
    if action == "recognized":
        rows = [r for r in rows if r["recognized"] is not False]
    elif action == "unrecognized":
        rows = [r for r in rows if r["recognized"] is False]
    if input != "all":
        rows = [r for r in rows if r["input"] == input]
    if direction != "all":
        rows = [r for r in rows if _has_direction(r, direction)]
    rows = ctrl_threads.arrange(rows[:limit], everything)
    logs = ctrl_threads.webhook_logs(data_dir)
    for r in rows:
        if r.get("source") == "Grok Bot" and r.get("direction") == "from" and r.get("pair_id") in logs:
            r["log"] = logs[r["pair_id"]]
    _mark_risky(data_dir, rows)
    got = [r for r in rows if r.get("channel") == "whatsapp" and r.get("direction") == "to"]
    if got:
        from mac_app import ctrl_whatsapp
        names = ctrl_whatsapp.senders(Path(data_dir), [r.get("body") for r in got])
        found = {id(r): name for r, name in zip(got, names)}
        rows = [{**r, "contact": found[id(r)]} if id(r) in found else r for r in rows]
    return [{**r, "reader": reader_item(r),
             "category": r["source"] if r["source"].lower() == r["channel"].lower() else f"{r['source']} · {r['channel']}"} for r in rows]


# Long, read-only results (digests, bookmarks, clip answers, announcements) live in the Reader; Chat keeps a header and a button.
READER_SOURCES = ("Desk digest", "X bookmarks")
READER_CHANNELS = ("clips", "videos", "announcement", "x-bookmarks", "stdio", "job-hunt", "content")
READER_MIN = 200


READER_LONG_SOURCES = {"Grok Bot": 400}  # long reports from these bots (watchlists, briefings); short answers stay in Chat


NEEDS_ANSWER = re.compile(r"waiting for your|needs your|your (?:yes|ok|approval|confirmation|answer)|"
                          r"(?:reply|say|answer|type) (?:yes|ok|no)\b|\bconfirm\b|\bapprove\b|\?\s*$", re.I)


def reader_item(row: dict) -> bool:
    """True for a long, read-only result. Anything waiting for the user's answer or action stays in Chat."""
    body = str(row.get("body") or "")
    size = len(body)
    if row.get("actions") or row.get("command"):
        return False
    if row.get("source") not in READER_SOURCES and (NEEDS_ANSWER.search(body[:400]) or NEEDS_ANSWER.search(body[-200:])):
        return False  # digests and bookmarks only quote headlines; everything else may be asking you something
    return (row.get("direction") == "to" and size > READER_MIN
            and (row.get("source") in READER_SOURCES or row.get("channel") in READER_CHANNELS
                 or size > READER_LONG_SOURCES.get(row.get("source"), 10 ** 9)))


CLIP_URL = re.compile(r"/media/clips/([A-Za-z0-9_-]{1,80})/(?:clip-([1-9])|(trailer))\.mp4")


MEME_HTTPS = re.compile(r"https://[^\"\s\\\\]+")
MEME_FILE = re.compile(r"memes/([a-f0-9]{16}\.(?:jpg|png|gif|webp))")
MEME_TYPES = {"jpg": "image/jpeg", "png": "image/png", "gif": "image/gif", "webp": "image/webp"}


def _memes(data_dir, blob):
    """The pictures of a meme hunt card with the text, tags and links kept next to them (data/memes/index.json)."""
    try:
        index = json.loads((Path(data_dir) / "memes" / "index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        index = {}
    by_hash = {n.split(".")[0]: n for n in index if isinstance(n, str)}
    out = []
    for url in dict.fromkeys(MEME_HTTPS.findall(blob.replace("\\/", "/"))):
        name = by_hash.get(hashlib.sha1(url.encode()).hexdigest()[:16])  # the file is named after its picture address
        if not name or not (Path(data_dir) / "memes" / name).is_file():
            continue
        info = index[name] if isinstance(index[name], dict) else {}
        out.append({"file": "/media/memes/" + name, "title": str(info.get("title") or "")[:80], "text": str(info.get("text") or "")[:300],
                    "tags": [str(t)[:30] for t in (info.get("tags") or [])[:8]], "page": str(info.get("page") or ""),
                    "video": str(info.get("video") or ""), "commercial": info.get("commercial") is not False})
    return out


MD_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
SUMMARY_ARTICLES = 6
SUMMARY_CHARS = 1500
SUMMARY_PROMPT = ("Summarise the latest news below for a trader in 5 to 7 short plain-text bullets, newest and most "
                  "market-moving first. No links, no markdown headings, no preamble.\n\n")


def inbox_summary(data_dir: Path, item_id: str, fetch=None, ask=None) -> dict:
    """A short summary of an inbox digest's latest headlines, made by reading those public pages (the crawler) and asking
    Gemini. Only public article text leaves the Mac. Cached per item in data/reader/summaries.json."""
    from concurrent.futures import ThreadPoolExecutor

    data_dir = Path(data_dir)
    cache_path = data_dir / "reader" / "summaries.json"
    try:
        cache = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    if isinstance(cache.get(item_id), dict) and cache[item_id].get("summary"):
        return {"summary": cache[item_id]["summary"]}
    item = next((i for i in inbox(data_dir, hours=0)["items"] if i["id"] == str(item_id)), None)
    if not item:
        return {"error": "That result is no longer in the inbox"}
    if not item.get("summarize"):
        return {"summary": ""}
    text = item["text"]
    news = text.split("Headlines", 1)[1] if "Headlines" in text else text
    seen, links = set(), []
    for title, url in MD_LINK.findall(news):
        if url not in seen:
            seen.add(url)
            links.append((title, url))
        if len(links) >= SUMMARY_ARTICLES:
            break
    if fetch is None or ask is None:
        rd = _load_module("vibi_reader", data_dir, "VIBI_READER_CORE", "reader.py")
        gem = _load_module("vibi_gemini_ask", data_dir, "VIBI_GEMINI_ASK", "gemini_ask.py")
        if rd is None or gem is None:
            return {"error": "The summary helpers are not installed"}
        fetch = fetch or (lambda url: rd.fetch_url_text(url)[1])
        ask = ask or (lambda q: gem.answer(data_dir, q)[0])

    def crawl(pair):
        title, url = pair
        try:
            body = " ".join(str(fetch(url)).split())[:SUMMARY_CHARS]
        except Exception:
            body = ""
        return f"- {title}\n  {body}" if body else f"- {title}"

    with ThreadPoolExecutor(max_workers=len(links) or 1) as pool:
        pages = list(pool.map(crawl, links))
    if not pages:
        return {"summary": ""}
    try:
        summary = str(ask(SUMMARY_PROMPT + "\n".join(pages))).strip()
    except Exception as exc:
        return {"error": "Could not summarise: " + str(exc)[:160]}
    if summary:
        cache[str(item_id)] = {"summary": summary, "ts": time.time()}
        cache = dict(list(cache.items())[-100:])
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(cache), encoding="utf-8")
        except OSError:
            pass
    return {"summary": summary}


INBOX_PREVIEW = 1200


def _hours(v) -> float:
    try:
        return max(0.0, float(v))
    except (TypeError, ValueError):
        return INBOX_HOURS


INBOX_HOURS = 24  # the list opens with the last day; the Reader asks for older ones when you scroll to the end


def inbox(data_dir: Path, limit: int = 200, brief: bool = False, hours: float = INBOX_HOURS) -> dict:
    """The Reader's inbox: every result Chat sends to the Reader, newest first, with its full text and clip links.
    `brief` cuts each text to INBOX_PREVIEW characters and marks it "more": the list does not need the long ones (a Desk
    digest is 40 KB, so the full list was over 1 MB); the Reader fetches one item whole when it is opened."""
    out = []
    for r in messages(data_dir, limit=1000, hours=hours):
        if not r.get("reader"):
            continue
        text = str(r.get("body") or r.get("summary") or "")
        first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
        blob = json.dumps([r.get("links"), r.get("ui")], default=str)
        found = {(m.group(1), int(m.group(2)) if m.group(2) else m.group(3)) for m in CLIP_URL.finditer(blob.replace("\\/", "/"))}
        clips = sorted(found, key=lambda c: (c[0], isinstance(c[1], int), str(c[1]).zfill(3)))  # the trailer first in its run
        out.append({"id": str(r["id"]), "source": r.get("source", ""), "time": r.get("time", ""), "title": first[:140] or r.get("source", ""),
                    "text": text, "links": [l for l in (r.get("links") or []) if isinstance(l, dict)][:40],
                    "clips": [{"run": a, "n": n} for a, n in clips],
                    "memes": _memes(data_dir, blob) if text.startswith("Meme hunt") else [],
                    "summarize": not clips and len(MD_LINK.findall(text)) >= 3})
        if brief and len(text) > INBOX_PREVIEW:
            out[-1]["text"], out[-1]["more"] = text[:INBOX_PREVIEW], True
        if len(out) >= limit:
            break
    return {"title": "Inbox", "items": out}


CHAT_TARGETS = ("claude", "grok", "gemini", "pi", "cursor", "cursorcli")
CHAT_LIMIT = 4000
FILE_LIMIT = 5 * 1024 * 1024


CLIP_FILE = re.compile(r"clips/([A-Za-z0-9_-]{1,80})/(clip-[1-9]\.mp4|still-[1-9]\.jpg|poster\.jpg|trailer\.mp4|all\.zip)")


def _clip_media(data_dir, found):
    """(bytes, content type) of a clipping-agent file under data/clips, or None."""
    root = (Path(data_dir) / "clips").resolve()
    file = (root / found.group(1) / found.group(2)).resolve()
    try:
        if root not in file.parents:
            return None
        if file.name == "all.zip":
            return _clip_zip(root, file.parent)
        return file.read_bytes(), "video/mp4" if file.suffix == ".mp4" else "image/jpeg"
    except OSError:
        return None


def _clip_zip(root, run):
    """Every clip of one run, and its poster, as a zip built in memory, or None when the run has no clips."""
    files = [f for f in sorted(run.glob("clip-[1-9].mp4")) + [run / "poster.jpg"]
             if f.is_file() and root in f.resolve().parents]
    if not any(f.suffix == ".mp4" for f in files):
        return None
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:  # stored: video and pictures are already compressed
        for f in files:
            z.write(f, f.name)
    return out.getvalue(), "application/zip"


def media(data_dir, media_id: str):
    """(bytes, content type) of a chat photo or video, found by the voice box's message board, or of a clip, or None."""
    clip = CLIP_FILE.fullmatch(media_id or "")
    if clip:
        return _clip_media(data_dir, clip)
    meme = MEME_FILE.fullmatch(media_id or "")
    if meme:
        try:
            return (Path(data_dir) / "memes" / meme.group(1)).read_bytes(), MEME_TYPES[meme.group(1).rsplit(".", 1)[1]]
        except OSError:
            return None
    board = _load_module("vibi_message_board", data_dir, "VIBI_MESSAGE_BOARD", "message_board.py")
    find = getattr(board, "media_file", None)
    if not find or not re.fullmatch(r"[a-f0-9]{8,32}", media_id or ""):
        return None
    found = find(Path(data_dir), media_id)
    try:
        return (found[0].read_bytes(), found[1]) if found else None
    except OSError:
        return None


def board(data_dir, query):
    """The message board for the Vibi app: newest first, `limit` rows (default 200, at most 1000) older than the
    `before` timestamp, optionally one `channel`; plus every channel with its count."""
    mod = _load_module("vibi_message_board", data_dir, "VIBI_MESSAGE_BOARD", "message_board.py")
    rows = list(mod.messages(Path(data_dir))) if mod else []
    rows.sort(key=lambda r: float(r.get("ts") or 0), reverse=True)
    channels = {}
    for r in rows:
        c = str(r.get("channel") or "general")
        channels[c] = channels.get(c, 0) + 1
    want = str(query.get("channel") or "")
    if want:
        rows = [r for r in rows if str(r.get("channel") or "general") == want]
    try:
        before = float(query.get("before") or 0)
    except ValueError:
        before = 0
    if before:
        rows = [r for r in rows if float(r.get("ts") or 0) < before]
    try:
        limit = min(max(int(query.get("limit") or 200), 1), 1000)
    except ValueError:
        limit = 200
    keep = ("id", "ts", "time", "source", "channel", "direction", "status", "summary", "body", "thread_id")
    return {"channels": sorted(channels.items(), key=lambda x: -x[1]), "more": len(rows) > limit,
            "messages": [{k: r.get(k) for k in keep} for r in rows[:limit]]}


def _mark_risky(data_dir: Path, rows: list):
    """A command also asks first when its wording is risky (the history log's own rule, used for actions)."""
    log = _load_module("vibi_history_log", data_dir, "VIBI_HISTORY_LOG", "plugin/history_log.py")
    check = getattr(log, "is_risky", None)
    for r in rows:
        c = r.get("command")
        if check and c and c["rerun"] and not c["risky"]:
            c["risky"] = bool(check("", c["text"]))


def reader(data_dir, method, path, query, body, token):
    """The voice box reader inside Ctrl, behind Ctrl's own sign-in. Returns (status, content-type, bytes)."""
    mod = _load_module("vibi_reader_http", data_dir, "VIBI_READER", "reader_http.py")
    if mod is None:
        return 404, "text/plain", b"the reader is not installed"
    if path == "/api/inbox-summary" and method == "GET":
        return 200, "application/json", json.dumps(inbox_summary(Path(data_dir), query.get("id", ""))).encode()
    if path == "/api/inbox" and method == "GET":
        return 200, "application/json", json.dumps(inbox(Path(data_dir), brief=query.get("brief") == "1", hours=_hours(query.get("hours")))).encode()
    if path == "/api/inbox-item" and method == "GET":
        item = next((i for i in inbox(Path(data_dir), hours=0)["items"] if i["id"] == query.get("id", "")), None)
        return (200, "application/json", json.dumps(item).encode()) if item else (404, "application/json", b'{"error": "not found"}')
    asked = urlencode({k: v for k, v in query.items() if k != "t"})
    # Ctrl has already checked who is asking, so the reader sees a request from this Mac.
    code, ctype, data = mod.handle(method, path + ("?" + asked if asked else ""), {"Host": "127.0.0.1"},
                                   body if isinstance(body, bytes) else b"", Path(data_dir))
    if path == "/" and code == 200:
        data = data.replace(b"__READER_TOKEN__", token.encode())
    return code, ctype.split(";")[0], data


def _load_module(name: str, data_dir: Path, env: str, rel: str):
    """A module of the voice box repo (next to the data dir), or None when it is not there."""
    import importlib.util

    mod_path = Path(os.environ.get(env) or Path(data_dir).parent / "server" / rel)
    if not mod_path.exists():
        return None
    folder = str(mod_path.parent)
    if folder not in sys.path:  # the module imports its siblings (cursor_task needs gemini_ask)
        sys.path.insert(0, folder)
    spec = importlib.util.spec_from_file_location(name, mod_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def save_upload(data_dir: Path, name: str, b64: str) -> Path:
    """Store a file picked in the Chat tab under data/uploads/. Returns its path. ValueError if unusable."""
    try:
        raw = base64.b64decode(b64 or "", validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("bad file")
    if not raw:
        raise ValueError("empty file")
    if len(raw) > FILE_LIMIT:
        raise ValueError("file too large (5 MB max)")
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(str(name or "file")).name).strip("._") or "file"
    dest = Path(data_dir) / "uploads" / f"{uuid.uuid4().hex[:6]}-{safe[:80]}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(raw)
    return dest


def save_uploads(data_dir: Path, file=None, files=None) -> list:
    """Store every file attached to one chat message (see save_upload). Returns the paths, in the order attached."""
    picked = [f for f in (files if isinstance(files, list) and files else [file]) if isinstance(f, dict)]
    if len(picked) > FILES_MAX:
        raise ValueError(f"at most {FILES_MAX} files")
    return [save_upload(data_dir, f.get("name"), f.get("data")) for f in picked]


def earlier_chat(data_dir: Path, text: str) -> str:
    """The chat before the reply `text` (see ctrl_threads.earlier), or "". A reply is sent even if this can't be read."""
    if not ctrl_threads.parse_reply(text):
        return ""
    try:
        rows = messages(data_dir, type="conversation", action="all")
        return ctrl_threads.earlier(rows, text, time.time())
    except Exception as e:
        print(f"[ctrl] no earlier chat for this reply: {type(e).__name__}", flush=True)
        return ""


def _ask_gemini_async(data_dir: Path, ask_mod, board_mod, text: str, path, context: str = "", thread_id: str = ""):
    """Answer on a thread (Gemini, OpenRouter if it fails) and file the result on the board."""
    label = f"{text}\n[file: {Path(path).name}]" if path else text

    def work():
        try:
            file = ask_mod.load_file(path) if path else None
            question = f"{text}\n\n{context}" if context else text
            answer, via = ask_mod.answer(Path(data_dir), question, file)
            body, status = f"Q: {label}\n\nA: {answer}" + (" (via OpenRouter)" if via == "openrouter" else ""), "done"
        except (RuntimeError, ValueError) as e:
            body, status = f"Q: {label}\n\n{e}", "failed"
        try:
            board_mod.post_message(body, Path(data_dir), source="Gemini", channel="gemini", direction="to", status=status, **_thread(thread_id))
        except (OSError, ValueError):
            pass

    threading.Thread(target=work, daemon=True, name="ctrl-gemini").start()


def _run_pi_async(data_dir: Path, pi_mod, board_mod, text: str, thread_id: str = ""):
    """Run Pi on a thread and file the masked question and answer on the board."""
    def work():
        try:
            body, status = f"Q: {pi_mod.mask(text)}\n\nA: {pi_mod.run(Path(data_dir), text)} (via Pi)", "done"
        except (RuntimeError, ValueError) as e:
            body, status = f"Q: {pi_mod.mask(text)}\n\n{e}", "failed"
        try:
            board_mod.post_message(body, Path(data_dir), source="Pi", channel="pi", direction="to", status=status, **_thread(thread_id))
        except (OSError, ValueError):
            pass

    threading.Thread(target=work, daemon=True, name="ctrl-pi").start()


def _run_cursor_async(data_dir: Path, cur_mod, board_mod, text: str, thread_id: str = ""):
    """Hand the task to a Cursor cloud agent on a thread; the launch and the pull request are filed on the board as "Cursor"."""
    def post(body, status):
        try:
            board_mod.post_message(body, Path(data_dir), source="Cursor", channel="cursor", direction="to", status=status, **_thread(thread_id))
        except (OSError, ValueError):
            pass

    threading.Thread(target=cur_mod.handoff, args=(Path(data_dir), text), kwargs={"post": post}, daemon=True, name="ctrl-cursor").start()


CURSOR_CLI_TIMEOUT = 600


def cursor_cli_binary() -> str | None:
    import shutil
    return shutil.which("cursor-agent") or (str(Path.home() / ".local" / "bin" / "cursor-agent")
                                           if (Path.home() / ".local" / "bin" / "cursor-agent").exists() else None)


def _run_cursor_cli_async(data_dir: Path, board_mod, text: str, thread_id: str = "", mask=lambda t: t, run=None):
    """Ask the local Cursor CLI (cursor-agent, print mode) in a scratch folder. No --force: it answers and proposes, it does not
    run commands or edit files. The masked answer is filed on the board as "Cursor CLI"."""
    work = Path(data_dir) / "cursor_cli"
    work.mkdir(parents=True, exist_ok=True)

    def go():
        import subprocess
        runner = run or subprocess.run
        try:
            r = runner([cursor_cli_binary(), "-p", "--output-format", "text", "--trust", "--workspace", str(work), mask(text)],
                       capture_output=True, text=True, timeout=CURSOR_CLI_TIMEOUT, cwd=str(work), stdin=subprocess.DEVNULL)
            out = (r.stdout or "").strip()
            body, status = (mask(out), "done") if r.returncode == 0 and out else (f"Cursor CLI failed ({r.returncode}): {mask((r.stderr or out)[-400:])}", "failed")
        except Exception as e:
            body, status = f"Cursor CLI failed: {type(e).__name__}", "failed"
        try:
            board_mod.post_message(f"Q: {mask(text)}\n\n{body}", Path(data_dir), source="Cursor CLI", channel="cursor", direction="to", status=status, **_thread(thread_id))
        except (OSError, ValueError):
            pass

    threading.Thread(target=go, daemon=True, name="ctrl-cursor-cli").start()


def _grok_webhook():
    """(url, auth) for the Grok Bot's webhook: this process's environment, else the voice server's launchd job (the Mac app is
    not started by launchd, so it does not inherit GROK_WEBHOOK_*). Never logged."""
    url, auth = os.environ.get("GROK_WEBHOOK_URL", "").strip(), os.environ.get("GROK_WEBHOOK_AUTH", "").strip()
    if not url:
        try:
            import plistlib
            env = plistlib.loads((Path.home() / "Library/LaunchAgents/com.voicebox.server.plist").read_bytes())
            env = env.get("EnvironmentVariables") or {}
            url, auth = str(env.get("GROK_WEBHOOK_URL", "")).strip(), str(env.get("GROK_WEBHOOK_AUTH", "")).strip()
        except Exception:
            pass
    return url, auth


def _log_nudge(data_dir: Path, mid: str, result: str) -> None:
    """One line per webhook call in data/grok/webhook.jsonl (shown in Chat). Never the URL, token or reply body."""
    row = {"id": mid, "ts": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"), "via": "Vibi Ctrl", "result": result}
    try:
        path = Path(data_dir) / ctrl_threads.WEBHOOK_LOG
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
    except OSError:
        pass
    print(f"[grok] webhook {mid}: {result}", flush=True)


def _nudge_grok(data_dir: Path, mid: str) -> None:
    """Wake the Grok Bot for request `mid` (it is nudged by webhook, not by polling): POST {"id","kind","url"} like the voice path."""
    url, auth = _grok_webhook()
    if not url:
        _log_nudge(data_dir, mid, "not sent, no webhook is set up")
        return
    headers = {"Content-Type": "application/json"}
    if auth:
        headers["Authorization"] = auth if auth.lower().startswith("bearer ") else f"Bearer {auth}"

    def post():
        import ssl, urllib.error, urllib.request
        try:  # the python.org build has no root certificates of its own: use macOS's bundle
            ctx = ssl.create_default_context(cafile="/etc/ssl/cert.pem") if os.path.exists("/etc/ssl/cert.pem") else None
            with urllib.request.urlopen(urllib.request.Request(
                    url, data=json.dumps({"id": mid, "kind": "task", "url": ""}).encode(), headers=headers, method="POST"),
                    timeout=10, context=ctx) as r:
                result = f"HTTP {r.status}"
        except urllib.error.HTTPError as e:
            result = f"failed, HTTP {e.code}"
        except Exception as e:  # the request file is still there for the bot to poll
            result = f"failed, {type(e).__name__}"
        _log_nudge(data_dir, mid, result)

    threading.Thread(target=post, daemon=True, name="grok-nudge").start()


NOT_LISTENING = "Saved for Claude, but no Claude session is listening. It will be read when one starts listening."


def listener_in(commands) -> bool:
    """True when one of these process command lines is a `vibi listen` that takes "voice box" messages."""
    for line in commands:
        m = re.match(r"\S*[Pp]ython\S*\s+(?:-\S+\s+)*\S*vibi listen\b(.*)", line.strip())
        if not m:
            continue
        project = re.search(r"--project[ =](.*?)(?= --|$)", m.group(1))
        # no --project: it comes from the listener's folder, which we can't see here, so don't claim nobody is there
        if not project or {"voice", "box"} <= set(re.findall(r"[a-z0-9]+", project.group(1).lower())):
            return True
    return False


def claude_listening() -> bool:
    try:
        out = subprocess.run(["ps", "-axo", "command="], capture_output=True, text=True, timeout=5, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return True  # can't tell: no warning
    return listener_in(out.splitlines())


def _thread(thread_id: str) -> dict:
    return {"thread_id": thread_id} if thread_id else {}


def chat_thread(data_dir: Path, text: str, new_thread: bool = False) -> str:
    """The thread id a typed message belongs to: the conversation a reply answers; else the latest thread, unless
    `new_thread` (the "New thread" box) starts a new one. A message is sent even if the chat can't be read."""
    reply = ctrl_threads.parse_reply(text)
    if new_thread and not reply:
        return ctrl_threads.thread_id_for([], text, time.time())
    try:
        rows = messages(data_dir, limit=sys.maxsize, hours=0, action="all") if reply or not new_thread else []
    except Exception:  # noqa: BLE001
        rows = []
    if not reply:
        return ctrl_threads.latest_thread_id(rows) or ctrl_threads.thread_id_for([], text, time.time())
    return ctrl_threads.thread_id_for(rows, text, time.time())


FILES_MAX = 4


def chat(data_dir: Path, to: str, text: str, file: dict = None, new_thread: bool = False, files: list = None, thread_id: str = "") -> dict:
    """Send a typed message from the Chat tab: to Claude (the voice box inbox the listener reads), to the Grok Bot
    (a `task` request in data/grok/requests) or to Gemini (answered in the background, OpenRouter if Gemini fails; the answer
    is posted on the board). Same file contracts the voice path uses, so replies show up in Chat. `file` is
    {"name", "data": base64}: saved under data/uploads/ and attached (Gemini reads it; Claude and Grok get its path)."""
    to, text = (to or "").lower(), (text or "").strip()
    if to not in CHAT_TARGETS:
        raise ValueError("to must be claude, grok, gemini, pi, cursor or cursorcli")
    if not text:
        raise ValueError("empty message")
    if len(text) > CHAT_LIMIT:
        raise ValueError("message too long")
    d, mid, now = Path(data_dir), uuid.uuid4().hex[:6], time.time()
    d.mkdir(parents=True, exist_ok=True)
    paths = save_uploads(d, file, files)
    path = paths[0] if paths else None  # Gemini reads one file; the others reach the agents that take paths
    attach = "".join(f"\n[attached file: {p}]" for p in paths)
    context = earlier_chat(d, text)
    tid = thread_id if isinstance(thread_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,40}", thread_id) else chat_thread(d, text, new_thread)  # a follow-up names its thread
    if to == "cursorcli":  # the local Cursor CLI answers in a scratch folder; nothing is edited or run
        board_mod = _load_module("vibi_message_board", d, "VIBI_MESSAGE_BOARD", "message_board.py")
        pi_mod = _load_module("vibi_pi_task", d, "VIBI_PI_TASK", "pi_task.py")
        if board_mod is None:
            raise ValueError("Cursor CLI is not available: update the voice note box repo")
        if not cursor_cli_binary():
            raise ValueError("Cursor CLI is not installed (cursor-agent)")
        _run_cursor_cli_async(d, board_mod, text + attach, tid, mask=getattr(pi_mod, "mask", lambda t: t))
        return {"id": mid, "to": to, "thread_id": tid}
    if to == "cursor":  # a Cursor cloud agent builds it on GitHub and opens a pull request; the board gets the launch and the result
        cur_mod = _load_module("vibi_cursor_task", d, "VIBI_CURSOR_TASK", "cursor_task.py")
        board_mod = _load_module("vibi_message_board", d, "VIBI_MESSAGE_BOARD", "message_board.py")
        if cur_mod is None or board_mod is None:
            raise ValueError("Cursor is not available: update the voice note box repo")
        if not cur_mod.key(d):
            raise ValueError(cur_mod.NOT_SET_UP)
        _run_cursor_async(d, cur_mod, board_mod, text, tid)
        return {"id": mid, "to": to, "thread_id": tid}
    if to == "pi":  # the task agent: a sandboxed run on a thread, the masked answer lands on the board as "Pi"
        pi_mod = _load_module("vibi_pi_task", d, "VIBI_PI_TASK", "pi_task.py")
        board_mod = _load_module("vibi_message_board", d, "VIBI_MESSAGE_BOARD", "message_board.py")
        if pi_mod is None or board_mod is None:
            raise ValueError("Pi is not available: update the voice note box repo")
        if not pi_mod.binary():
            raise ValueError("Pi is not installed")
        _run_pi_async(d, pi_mod, board_mod, text + attach, tid)
        return {"id": mid, "to": to, "thread_id": tid}
    if to == "gemini":
        ask_mod = _load_module("vibi_gemini_ask", d, "VIBI_GEMINI_ASK", "gemini_ask.py")
        board_mod = _load_module("vibi_message_board", d, "VIBI_MESSAGE_BOARD", "message_board.py")
        if ask_mod is None or board_mod is None:
            raise ValueError("Gemini is not available: update the voice note box repo")
        if not (ask_mod.gemini_key(d) or ask_mod.openrouter_key(d)):
            raise ValueError(ask_mod.NOT_SET_UP)
        _ask_gemini_async(d, ask_mod, board_mod, text, path, context, tid)
        return {"id": mid, "to": to, "thread_id": tid}
    text += attach
    if context:
        text += f"\n\n{context}"
    if to == "claude":
        row = {"id": mid, "ts": datetime.fromtimestamp(now).strftime("%Y-%m-%dT%H:%M:%S"), "text": text,
               "status": "new", "project": "voice box", "source": "Vibi Ctrl", "thread_id": tid}
        with open(d / ".to_claude.lock", "w") as lock:  # the lock vibi and the server use for this file
            fcntl.flock(lock, fcntl.LOCK_EX)
            with open(d / "to_claude.jsonl", "a") as f:
                f.write(json.dumps(row) + "\n")
        if not claude_listening():
            return {"id": mid, "to": to, "thread_id": tid, "note": NOT_LISTENING}
    else:
        req = d / "grok" / "requests"
        req.mkdir(parents=True, exist_ok=True)
        tmp = req / f".{mid}.tmp"
        tmp.write_text(json.dumps({"id": mid, "kind": "task", "url": "", "prompt": text,
                                   "created": datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S"),
                                   "reason": "Vibi Ctrl chat", "thread_id": tid, **({"file": str(path), "files": [str(p) for p in paths]} if path else {})}))
        tmp.replace(req / f"{mid}.json")
        _nudge_grok(d, mid)
    return {"id": mid, "to": to, "thread_id": tid}


def siri_chat(data_dir: Path, text: str, file=None, confirmed: bool = False) -> dict:
    """A Chat tab message for Siri. ``server/siri_chat.py`` in the voice-box repo runs the Shortcut and files the reply.

    A missing Shortcut or a computer that is not a Mac comes back inside ``note`` (the module does not raise for those).
    """
    if file:
        raise ValueError("files can't be sent to Siri")
    said = " ".join(str(text or "").split())
    if not said or len(said) > CHAT_LIMIT:
        raise ValueError("empty or too long")
    mod = _load_module("vibi_siri_chat", data_dir, "VIBI_SIRI_CHAT", "siri_chat.py")
    if mod is None or not hasattr(mod, "chat_turn"):
        raise ValueError("Send to Siri is not available: update the voice note box repo")
    result = mod.chat_turn(Path(data_dir), said, confirmed=confirmed)
    return {"id": str(result.get("id") or ""), "to": "siri", "note": result.get("reply") or result.get("spoken") or "",
            "ok": bool(result.get("ok")), "confirm": bool(result.get("needs_confirmation"))}


# --- microphone (Chat tab) ------------------------------------------------------------------------
STT_URL = "http://127.0.0.1:9300/v1/audio/transcriptions"  # the voice box's speech service, as the voice server uses it


def transcribe(audio_b64: str, url: str = None) -> dict:
    """{"text"} for a WAV recorded in the Chat tab ({"audio": base64}). Nothing is kept or sent anywhere else. The owner
    gate is skipped: the panel's token already says who this is, as for a typed message. ValueError says what went wrong."""
    import urllib.request

    try:
        raw = base64.b64decode(audio_b64 or "", validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("bad recording")
    if not raw.startswith(b"RIFF"):
        raise ValueError("bad recording")
    if len(raw) > FILE_LIMIT:
        raise ValueError("recording too long")
    edge = uuid.uuid4().hex
    body = (f'--{edge}\r\nContent-Disposition: form-data; name="file"; filename="mic.wav"\r\n'
            "Content-Type: audio/wav\r\n\r\n").encode() + raw + f"\r\n--{edge}--\r\n".encode()
    request = urllib.request.Request(url or os.environ.get("VIBI_STT_URL") or STT_URL, data=body, method="POST",
                                     headers={"Content-Type": f"multipart/form-data; boundary={edge}", "X-Bypass-Gate": "1"})
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            text = " ".join(str(json.loads(response.read()).get("text", "")).split())
    except (OSError, ValueError, AttributeError):
        raise ValueError("the speech service did not answer")
    if not text:
        raise ValueError("no words heard")
    return {"text": text}


# --- todos (shared with the voice tools through data/todos.jsonl) ----------------------------------
def note_typed(data_dir: Path, to: str, text: str):
    """Mark in the history log that this command came from the panel; the server logs it like a spoken one."""
    try:
        log = _load_module("vibi_history_log", data_dir, "VIBI_HISTORY_LOG", "plugin/history_log.py")
        if log is not None:
            log.record("typed", name=to, said=text, source="typed", data_dir=Path(data_dir), text=text)
    except Exception:
        pass  # only the voice / typed label is lost


PENDING = "typed_pending.json"


def set_pending(data_dir: Path, text, done=None):
    """Note the typed command that is waiting for its answer (None clears it, only if it is still `done`)."""
    path = Path(data_dir) / PENDING
    if text is not None:
        path.write_text(json.dumps({"text": text, "since": time.time()}))
    elif done is None or (pending_typed(data_dir) or {}).get("text") == done:
        path.unlink(missing_ok=True)


def pending_typed(data_dir: Path):
    return ctrl_voice.pending_typed(Path(data_dir))


def _todo_store(data_dir: Path):
    return _load_module("vibi_todo_store", data_dir, "VIBI_TODO_STORE", "todo_store.py")


def _need_todo_store(data_dir: Path):
    store = _todo_store(data_dir)
    if store is None:
        raise ValueError("Todos are not available: update the voice note box repo")
    return store


def todos(data_dir: Path) -> list:
    return _need_todo_store(data_dir).todos(data_dir)


def todo_op(data_dir: Path, op: str, text: str = "", id_: str = "") -> dict:
    """One change from the Todo tab. ValueError for bad input, KeyError for an unknown id."""
    store = _need_todo_store(data_dir)
    if op == "add":
        return store.add(data_dir, text, source="panel")
    if op in ("done", "reopen"):
        return store.set_done(data_dir, id_, op == "done")
    if op == "delete":
        return store.delete(data_dir, id_)
    raise ValueError("unknown todo operation")


def todo_chat(data_dir: Path, to: str, text: str, file=None):
    """A Chat tab message that is for the todo list: anything sent to "Todo list", a todo command typed to Vibi ("add a
    todo ...") or "todo: ..." to Claude / Grok / Gemini. Handled here (no agent involved) and the reply is filed on the
    board. Returns None for every other message."""
    to, text = (to or "").lower(), (text or "").strip()
    if to == "todo":
        store = _need_todo_store(data_dir)
        if file:
            raise ValueError("files can't be added to a todo")
        if not text or len(text) > CHAT_LIMIT:
            raise ValueError("empty or too long")
        command = store.parse_command(text) or ("add", text)
    else:
        explicit = to in CHAT_TARGETS and re.match(r"to-?do\s*:", text, re.I)
        if file or not (to == "vibi" or explicit):
            return None
        store = _todo_store(data_dir)
        command = store.parse_command(text) if store else None
        if command is None:
            return None
    reply = store.run_command(data_dir, command, source="chat")
    board = _load_module("vibi_message_board", data_dir, "VIBI_MESSAGE_BOARD", "message_board.py")
    if board is not None:
        try:
            board.post_message(f"Q: {text}\n\nA: {reply}", Path(data_dir), source="Todo", channel="todo")
        except (OSError, ValueError):
            pass  # the todo is saved; only the chat history line is missing
    return {"id": "", "to": "todo", "note": reply}


def history(data_dir: Path, kind: str, limit: int = 100) -> list:
    d = Path(data_dir)
    rows = []
    if kind == "notes":
        for n in _jsonl(d / "notes.jsonl"):
            rows.append(_row(f"n{n.get('id')}", n.get("ts"), n.get("text", ""), "saved", n.get("tag", ""), source="note"))
        for r in _jsonl(d / "reminders.jsonl"):
            rows.append(_row(f"r{r.get('id')}", r.get("created"), r.get("text", ""), "done" if r.get("done") else "pending",
                             f"due {r.get('due', '')}", source="reminder"))
    elif kind == "actions":
        for a in _jsonl(d / "history.jsonl"):
            if a.get("kind") == "action":
                said = a.get("said") or ""
                rows.append(_row(a["id"], a.get("ts"), a.get("name", ""), a.get("status", "ok"),
                                 " | ".join(x for x in (a.get("args"), a.get("result"), a.get("text")) if x), bool(a.get("risky")),
                                 said or None, a.get("source", "")))
    elif kind == "commands":
        for c in _jsonl(d / "history.jsonl"):
            if c.get("kind") == "command":
                rows.append(_row(c["id"], c.get("ts"), c.get("said", ""), "heard", "", False, c.get("said") or None, "voice"))
        for m in _jsonl(d / "to_claude.jsonl"):
            rows.append(_row(f"i{m.get('id')}", m.get("ts"), m.get("text", ""), m.get("status", ""), "", False, None, "inbox"))
    else:
        raise ValueError(kind)
    rows.sort(key=lambda r: r["ts"], reverse=True)
    return rows[:limit]


def find_rerun(data_dir: Path, kind: str, id_: str):
    """The spoken text to replay for an entry, plus whether it is risky; None when it cannot be rerun. Kind "chat" is
    a command entry of the Chat timeline."""
    if kind == "chat":
        for r in messages(data_dir, limit=sys.maxsize, hours=0, type="commands", action="all"):
            if r["id"] == id_ and r["command"]["rerun"]:
                return {"text": r["command"]["text"], "risky": r["command"]["risky"]}
        return None
    for r in history(data_dir, kind, limit=100000):
        if r["id"] == id_ and r["rerun"]:
            return {"text": r["rerun"], "risky": r["risky"]}
    return None


# --- voice style (shared with the server through data/voice_style) -------------------------------
STYLES = ("flirty", "plain")


def get_style(data_dir: Path) -> str:
    s = _read(Path(data_dir) / "voice_style").lower()
    return s if s in STYLES else "flirty"


def set_style(data_dir: Path, style: str) -> str:
    style = (style or "").strip().lower()
    if style not in STYLES:
        raise ValueError("style must be flirty or plain")
    (Path(data_dir) / "voice_style").write_text(style)
    return style


# --- components --------------------------------------------------------------------------------
def _run(cmd, timeout=5) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def launchd_status(label: str, uid: int = None, run=_run) -> dict:
    out = run(["launchctl", "print", f"gui/{uid if uid is not None else os.getuid()}/{label}"])
    if not out:
        return {"running": False, "pid": None, "detail": "not loaded"}
    pid = re.search(r"^\s*pid = (\d+)", out, re.M)
    state = re.search(r"^\s*state = (\w+)", out, re.M)
    code = re.search(r"last exit code = (-?\d+)", out)
    return {"running": bool(pid), "pid": int(pid.group(1)) if pid else None,
            "detail": (state.group(1) if state else "") + (f", last exit {code.group(1)}" if code and not pid else "")}


STAMP = re.compile(r"^(\d{6} \d\d:\d\d:\d\d|\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d)")


def last_error_at(log: Path, tail_bytes: int = 200_000) -> str:
    """When the line last_error() reports was logged ("Nov 28 02:21"): its own time stamp or the nearest one above it
    (a traceback has none), else when the log was last written, said as such. Empty when there is no error."""
    try:
        with open(log, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - tail_bytes))
            lines = f.read().decode("utf-8", "replace").splitlines()
        written = os.path.getmtime(log)
    except OSError:
        return ""
    at = next((i for i in range(len(lines) - 1, -1, -1) if ERR_LINE.search(lines[i])), None)
    if at is None:
        return ""
    for line in reversed(lines[max(0, at - 200):at + 1]):
        m = STAMP.match(line)
        if m:
            try:
                form = "%y%m%d %H:%M:%S" if m[1][6] == " " else "%Y-%m-%d %H:%M:%S"
                return datetime.strptime(m[1].replace("T", " "), form).strftime("%b %d %H:%M")
            except ValueError:
                continue
    return datetime.fromtimestamp(written).strftime("%b %d %H:%M") + " or earlier"


def last_error(log: Path, tail_bytes: int = 200_000) -> str:
    try:
        with open(log, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - tail_bytes))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    for line in reversed(lines):
        if ERR_LINE.search(line):
            return SECRET.sub("***", " ".join(line.split()))[:200]
    return ""


def _read(p: Path) -> str:
    try:
        return p.read_text().strip()
    except OSError:
        return ""


def _alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def components(data_dir: Path, server_dir: Path, status=launchd_status, now=time.time) -> list:
    d = Path(data_dir)
    out = []

    def add(key, name, running, pid="", detail="", error="", restart=None, error_at=""):
        out.append({"key": key, "name": name, "running": running, "pid": pid, "detail": detail, "error": error,
                    "error_at": error_at if error else "", "restart": restart})

    for key, name, logf in (("server", "Voice server", d / "logs" / "server.log"), ("whisper", "Whisper", d / "logs" / "whisper.log")):
        s = status(LABELS[key])
        add(key, name, s["running"], s["pid"], s["detail"], last_error(logf), LABELS[key], last_error_at(logf))
    app_log = Path(server_dir) / "data" / "mac_app.log"
    add("macapp", "Mac app", True, os.getpid(), "this app", last_error(app_log), "macapp", last_error_at(app_log))
    # board link
    link = _read(d / "board_link") or "auto"
    hb = _read(d / "board_heartbeat")
    age = now() - float(hb) if hb.replace(".", "", 1).isdigit() else None
    silent = _read(d / "silent_until")
    ble = _read(d / "board_ble")
    online = age is not None and age < 300
    parts = [f"link: {link}", "BLE linked" if ble and _alive(ble) else "Wi-Fi/auto",
             f"heartbeat {int(age)}s ago" if age is not None else "no heartbeat"]
    muted = (d / "muted").exists()
    if muted:
        parts.insert(0, "MUTED (board and Mac are off)")
    if silent and silent.replace(".", "", 1).isdigit() and float(silent) > now():
        parts.append("SILENT until " + datetime.fromtimestamp(float(silent)).strftime("%H:%M"))
    add("board", "Board link", online, "", ", ".join(parts))
    out[-1]["muted"] = muted
    # notification collector: runs inside the voice server; status.json holds its last problem
    st = {}
    try:
        st = json.loads(_read(d / "notifications" / "status.json") or "{}")
    except ValueError:
        pass
    add("notif", "Notification collector", bool(out[0]["running"]) and not st.get("error"), out[0]["pid"],
        "runs inside the voice server", str(st.get("error") or st.get("problem") or "")[:200], LABELS["server"],
        datetime.fromtimestamp(st["ts"]).strftime("%b %d %H:%M") if isinstance(st.get("ts"), (int, float)) else "")
    topic = _read(d / "ntfy_topic")
    add("ntfy", "ntfy topic", bool(topic), "", topic or "not set")
    tv = _read(d / "tv_mac.txt")
    add("tv", "TV", bool(tv), "", f"TV {tv}" if tv else "not configured")
    cu = d / "computer_use"
    busy = (cu / "state.json").exists()
    last = {}
    try:
        last = json.loads(_read(cu / "last_run.json") or "{}")
    except ValueError:
        pass
    add("cu", "Computer use", True, "", "RUNNING a task" if busy else ("idle; last: " + str(last.get("task", "none"))[:60]))
    return out


def _kick(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    return r.returncode, (r.stderr or "").strip()[:200]


def restart(key: str, uid: int = None, kick=_kick, status=launchd_status, relaunch=None) -> dict:
    """launchctl kickstart -k gui/<uid>/<label>. The Mac app restarts itself, so that one is kicked in the background
    (or Vibi.app is relaunched through `relaunch` when it is not a loaded launchd job, e.g. started from the Dock)."""
    label = LABELS.get(key) or (key if key in LABELS.values() else None)
    if not label:
        return {"ok": False, "error": "unknown component"}
    u = uid if uid is not None else os.getuid()
    cmd = ["launchctl", "kickstart", "-k", f"gui/{u}/{label}"]
    if label == LABELS["macapp"]:
        # kickstart only re-runs `open -a Vibi.app`, which does nothing while the app is running: quit it, then reopen
        app = Path.home() / "Applications/Vibi.app"
        subprocess.Popen(["sh", "-c", f"sleep 1; pkill -f '[m]ac_app'; pkill -x Vibi; sleep 2; open '{app}'"], start_new_session=True)
        return {"ok": True, "note": "restarting the Mac app in 3 s"}
    rc, err = kick(cmd)
    return {"ok": rc == 0, "error": err}
