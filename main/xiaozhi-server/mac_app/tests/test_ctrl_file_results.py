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
