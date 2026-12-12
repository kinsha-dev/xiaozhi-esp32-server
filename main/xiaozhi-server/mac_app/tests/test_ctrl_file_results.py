"""File search cards: a picture preview, and an Open button on the newest search only."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

HTML = (Path(__file__).parents[1] / "ctrl_ui" / "index.html").read_text(encoding="utf-8")


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_newest_search_card_can_be_opened_and_cards_show_their_preview():
    start = HTML.index("const CHAT_NAMES")
    code = HTML[start:HTML.index("/* ---- Reply menu", start)]
    reply = re.search(r"^const REPLY_FROM=.*\n(?:const replyTarget=.*\n)", HTML, re.M).group(0)

    def row(id_, ts, body, **extra):
        return {"id": id_, "ts": ts, "source": "files", "channel": "files", "direction": "to", "status": "done",
                "category": "files", "time": "t", "type": "other", "body": body, **extra}

    media = {"id": "0123456789abcdef", "kind": "image", "name": "shot (2).png"}
    rows = [  # newest first
        row("3", 3, "No matching files."),
        row("2", 2, "Latest screenshots:\n1. shot (2).png (Downloads)\n2. b.png (docs)", media=media),
        row("1", 1, "1. old.png (Downloads)", media=media),
    ]
    script = f"""{reply}{code}
console.log(JSON.stringify(chatMessagesUpdate({json.dumps(rows)}).updateDataModel.value))"""
    out = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    by = {b["rowKey"]: b for b in out}
    assert by["2"]["openFirst"] == "shot (2).png" and by["2"]["media"] == media
    assert "openFirst" not in by["1"] and by["1"]["media"] == media
    assert "openFirst" not in by["3"] and "media" not in by["3"]
    assert 'open:{"@path":"openFirst"}' in HTML and '{to:"vibi",text:"open result 1"}' in HTML


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_file_and_github_results_can_be_replied_to():
    start = HTML.index("const CHAT_NAMES")
    code = HTML[start:HTML.index("/* ---- Reply menu", start)]
    reply = re.search(r"^const REPLY_FROM=.*\n(?:const replyTarget=.*\n)", HTML, re.M).group(0)
    rows = [{"id": "5", "ts": 5, "source": "files", "channel": "files", "direction": "to", "status": "done",
             "category": "files", "time": "t", "type": "other", "body": "GitHub matches for x:\n1. [commit] a"}]
    script = f"""{reply}{code}
console.log(JSON.stringify(chatMessagesUpdate({json.dumps(rows)}).updateDataModel.value))"""
    out = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    target = out[0]["reply"]
    assert target["to"] == "vibi" and target["who"] == "Files" and "GitHub matches" in target["quote"]


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_reader_results_show_header_and_button_only():
    start = HTML.index("const CHAT_NAMES")
    code = HTML[start:HTML.index("/* ---- Reply menu", start)]
    reply = re.search(r"^const REPLY_FROM=.*\n(?:const replyTarget=.*\n)", HTML, re.M).group(0)
    long = "Desk digest (1 of 4 sources not fresh)\n" + "Headline line\n" * 40
    rows = [{"id": "9", "ts": 9, "source": "Desk digest", "channel": "stdio", "direction": "to", "status": "done",
             "category": "Desk digest · stdio", "time": "t", "type": "other", "body": long, "reader": True,
             "links": [{"title": "a", "url": "https://example.com/a"}]}]
    script = f"""{reply}{code}
console.log(JSON.stringify(chatMessagesUpdate({json.dumps(rows)}).updateDataModel.value))"""
    out = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    b = out[0]
    assert b["text"] == "Desk digest (1 of 4 sources not fresh)" and b["readerOpen"] == "9"
    assert "links" not in b and "clamp" not in b
    assert 'href=`/reader?t=${T}#inbox=' in HTML and 'readerOpen:{"@path":"readerOpen"}' in HTML


def test_inbox_lists_reader_results_with_clips(tmp_path, monkeypatch):
    from mac_app import ctrl_backend as be
    rows = [{"id": "1", "ts": 2, "source": "Vibi", "channel": "clips", "direction": "to", "body": "Clips ready\n" + "x" * 300,
             "links": [{"title": "c", "url": "http://127.0.0.1:1/media/clips/run1/clip-2.mp4"}], "time": "t"},
            {"id": "2", "ts": 1, "source": "Claude", "channel": "inbox", "direction": "to", "body": "y" * 500, "time": "t"},
            {"id": "3", "ts": 0, "source": "Vibi", "channel": "clips", "direction": "to", "body": "short", "time": "t"}]
    monkeypatch.setattr(be, "messages", lambda *a, **k: [{**r, "reader": be.reader_item(r)} for r in rows])
    out = be.inbox(tmp_path)
    assert [i["id"] for i in out["items"]] == ["1"]
    assert out["items"][0]["clips"] == [{"run": "run1", "n": 2}] and out["items"][0]["title"] == "Clips ready"


def test_inbox_summary_crawls_headlines_only_and_caches(tmp_path, monkeypatch):
    from mac_app import ctrl_backend as be
    body = ("Desk digest\nUpcoming events (1):\nDec 09 · [Event](https://e.example/1)\nHeadlines (3):\n"
            "NVDA: [One](https://a.example/1) — X\nNVDA: [Two](https://a.example/2) — Y\nNVDA: [One again](https://a.example/1)\n" + "z" * 200)
    rows = [{"id": "d1", "ts": 1, "source": "Desk digest", "channel": "stdio", "direction": "to", "body": body, "time": "t"}]
    monkeypatch.setattr(be, "messages", lambda *a, **k: [{**r, "reader": be.reader_item(r)} for r in rows])
    seen, prompts = [], []
    fetch = lambda url: seen.append(url) or "article text for " + url
    ask = lambda q: prompts.append(q) or "- NVDA filing delayed"
    assert be.inbox(tmp_path)["items"][0]["summarize"] is True
    assert be.inbox_summary(tmp_path, "d1", fetch=fetch, ask=ask) == {"summary": "- NVDA filing delayed"}
    assert sorted(seen) == ["https://a.example/1", "https://a.example/2"]  # headlines only, no events, no repeats
    assert "https://" not in prompts[0].split("\n\n", 1)[0]
    # cached: no second crawl or ask
    assert be.inbox_summary(tmp_path, "d1", fetch=fetch, ask=ask) == {"summary": "- NVDA filing delayed"}
    assert len(prompts) == 1
    assert be.inbox_summary(tmp_path, "nope", fetch=fetch, ask=ask)["error"]


def test_long_grok_reports_and_jobs_go_to_the_reader_short_answers_stay():
    from mac_app import ctrl_backend as be
    row = {"source": "Grok Bot", "channel": "handoff", "direction": "to"}
    assert be.reader_item({**row, "body": "w" * 700}) is True
    assert be.reader_item({**row, "body": "w" * 300}) is False
    assert be.reader_item({**row, "direction": "from", "body": "w" * 700}) is False
    assert be.reader_item({**row, "channel": "job-hunt", "body": "Job 140: NEW " + "w" * 250}) is True


def test_messages_waiting_for_an_answer_stay_in_chat():
    from mac_app import ctrl_backend as be
    row = {"source": "Vibi", "channel": "clips", "direction": "to"}
    pad = "\n1. Title idea that is long enough to count" * 8
    assert be.reader_item({**row, "body": "Poster and titles are ready." + pad}) is True
    assert be.reader_item({**row, "body": "Waiting for your yes to upload 5 clips to YouTube, in this order:" + pad}) is False
    assert be.reader_item({**row, "body": "Clips are ready." + pad + "\nShall I upload them?"}) is False
    assert be.reader_item({**row, "body": "Reply yes to upload." + pad}) is False


def test_content_harness_runs_go_to_the_reader():
    from mac_app import ctrl_backend as be
    row = {"source": "Content harness", "channel": "content", "direction": "to", "body": "Trend content: x\n" + "y" * 400}
    assert be.reader_item(row) is True


def test_inbox_lists_the_trailer_with_the_clips(tmp_path, monkeypatch):
    from mac_app import ctrl_backend as be
    rows = [{"id": "1", "ts": 2, "source": "Vibi", "channel": "clips", "direction": "to", "body": "Trailer ready\n" + "x" * 300,
             "links": [{"title": "Clip", "url": "http://h/media/clips/run1/clip-2.mp4"},
                       {"title": "Trailer", "url": "http://h/media/clips/run1/trailer.mp4"}], "time": "t"}]
    monkeypatch.setattr(be, "messages", lambda *a, **k: [{**r, "reader": be.reader_item(r)} for r in rows])
    assert be.inbox(tmp_path)["items"][0]["clips"] == [{"run": "run1", "n": "trailer"}, {"run": "run1", "n": 2}]


def test_inbox_lists_meme_hunt_pictures_with_their_text(tmp_path, monkeypatch):
    import json
    from mac_app import ctrl_backend as be
    import hashlib
    url = "https://img.example/cat.jpg"
    name = hashlib.sha1(url.encode()).hexdigest()[:16] + ".jpg"
    (tmp_path / "memes").mkdir()
    (tmp_path / "memes" / name).write_bytes(b"x")
    (tmp_path / "memes" / "index.json").write_text(json.dumps({name: {
        "title": "Cat", "text": "A cat slumps.", "tags": ["cat"], "page": "https://memecub.com/meme/x", "video": "", "commercial": False}}))
    rows = [{"id": "1", "ts": 2, "source": "Vibi", "channel": "videos", "direction": "to", "time": "t",
             "body": "Meme hunt for cat: 1 memes.\n" + "1. Cat\n" * 40,
             "ui": {"components": [{"id": "i", "component": "Image", "url": url}]}}]
    monkeypatch.setattr(be, "messages", lambda *a, **k: [{**r, "reader": be.reader_item(r)} for r in rows])
    memes = be.inbox(tmp_path)["items"][0]["memes"]
    assert memes == [{"file": "/media/memes/" + name, "title": "Cat", "text": "A cat slumps.", "tags": ["cat"],
                      "page": "https://memecub.com/meme/x", "video": "", "commercial": False}]
