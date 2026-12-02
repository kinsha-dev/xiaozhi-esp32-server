from pathlib import Path
from types import SimpleNamespace

import pytest

from mac_app import ctrl_backend as be

HTML = (Path(__file__).resolve().parents[1] / "ctrl_ui" / "index.html").read_text()


def test_cursor_is_a_target_type_and_in_the_pickers():
    assert "cursor" in be.CHAT_TARGETS and "cursor" in be.CONVERSATION_TYPES
    assert be.message_type({"source": "Cursor", "channel": "cursor"}) == "cursor"
    assert HTML.count('{label:"Cursor (cloud build)",value:"cursor"}') == 3
    assert '"Cursor":"cursor"' in HTML and 'r.source=="Cursor"' in HTML


def test_chat_to_cursor_hands_the_task_over_in_the_background(tmp_path, monkeypatch):
    got = []
    cur = SimpleNamespace(key=lambda d: "k", NOT_SET_UP="x", handoff=lambda d, t, post=None: got.append((t, post("body", "done"))))
    board = SimpleNamespace(post_message=lambda body, d, **kw: got.append((body, kw["source"])))
    monkeypatch.setattr(be, "_load_module", lambda name, d, env, rel: cur if "cursor_task" in rel else board)
    monkeypatch.setattr(be.threading, "Thread", lambda target, args=(), kwargs=None, **kw: SimpleNamespace(start=lambda: target(*args, **(kwargs or {}))))
    assert be.chat(tmp_path, "cursor", "build the thing")["to"] == "cursor"
    assert ("body", "Cursor") in got and any(t == "build the thing" for t, _ in [g for g in got if isinstance(g[0], str)])


def test_chat_to_cursor_without_a_key_says_how_to_set_up(tmp_path, monkeypatch):
    cur = SimpleNamespace(key=lambda d: "", NOT_SET_UP="Cursor is not set up.")
    monkeypatch.setattr(be, "_load_module", lambda *a: cur)
    with pytest.raises(ValueError, match="not set up"):
        be.chat(tmp_path, "cursor", "x")
