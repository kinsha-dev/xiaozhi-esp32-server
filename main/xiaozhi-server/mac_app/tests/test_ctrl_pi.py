from pathlib import Path
from types import SimpleNamespace

import pytest

from mac_app import ctrl_backend as be

HTML = (Path(__file__).resolve().parents[1] / "ctrl_ui" / "index.html").read_text()


def test_pi_is_a_chat_target_and_a_conversation_type():
    assert "pi" in be.CHAT_TARGETS and "pi" in be.CONVERSATION_TYPES
    assert be.message_type({"source": "Pi", "channel": "pi"}) == "pi"


def test_pi_is_in_every_recipient_picker_and_name_map():
    assert HTML.count('{label:"Pi (task agent)",value:"pi"}') == 3
    assert '"Pi":"pi"' in HTML and 'r.source=="Pi"' in HTML


def test_chat_to_pi_runs_it_in_the_background_and_posts_the_answer(tmp_path, monkeypatch):
    posted, ran = [], []
    pi = SimpleNamespace(binary=lambda: "/bin/pi", mask=lambda t: t, run=lambda d, t: ran.append(t) or "done it")
    board = SimpleNamespace(post_message=lambda body, d, **kw: posted.append((body, kw)))
    monkeypatch.setattr(be, "_load_module", lambda name, d, env, rel: pi if "pi_task" in rel else board)
    monkeypatch.setattr(be.threading, "Thread", lambda target, **kw: SimpleNamespace(start=target))
    assert be.chat(tmp_path, "pi", "tidy the notes")["to"] == "pi"
    assert ran == ["tidy the notes"]
    assert posted[0][1]["source"] == "Pi" and "A: done it (via Pi)" in posted[0][0]


def test_chat_to_pi_without_pi_installed_is_a_plain_error(tmp_path, monkeypatch):
    pi = SimpleNamespace(binary=lambda: None)
    monkeypatch.setattr(be, "_load_module", lambda *a: pi)
    with pytest.raises(ValueError, match="Pi is not installed"):
        be.chat(tmp_path, "pi", "x")
