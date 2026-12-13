import json

from mac_app import ctrl_backend, ctrl_threads


def row(id_, ts, source, direction, body, **extra):
    return {"id": id_, "ts": ts, "time": "Dec 07 10:00", "source": source, "direction": direction, "body": body, **extra}


def test_same_thread_id_is_one_thread():
    rows = ctrl_threads.link([row("a", 1, "Claude", "from", "do x", thread_id="t-1"), row("b", 2, "Claude", "to", "done", thread_id="t-1"),
                              row("c", 3, "Claude", "to", "other", thread_id="t-2")])
    assert rows[0]["thread"] == rows[1]["thread"] == "a" and rows[1]["nest"]
    assert not rows[2].get("thread")


def test_reply_reuses_the_original_id():
    rows = [row("a", 1, "Claude", "to", "the build is done", thread_id="t-0123abcd")]
    text = "Replying to Claude (Dec 07 10:00):\n> the build is done\nship it"
    assert ctrl_threads.thread_id_for(rows, text, 5) == "t-0123abcd"
    assert ctrl_threads.thread_id_for(rows, "something new", 5) != "t-0123abcd"


def test_chat_writes_the_id(tmp_path, monkeypatch):
    monkeypatch.setattr(ctrl_backend, "claude_listening", lambda *a, **k: True)
    out = ctrl_backend.chat(tmp_path, "claude", "hello")
    sent = json.loads((tmp_path / "to_claude.jsonl").read_text())
    assert out["thread_id"] == sent["thread_id"] and sent["thread_id"].startswith("t-")


def test_latest_thread_continues_unless_new_thread(tmp_path, monkeypatch):
    monkeypatch.setattr(ctrl_backend, "claude_listening", lambda *a, **k: True)
    first = ctrl_backend.chat(tmp_path, "claude", "hello")["thread_id"]
    monkeypatch.setattr(ctrl_backend, "messages", lambda *a, **k: [{"id": "a", "ts": 1e12, "thread_id": first}])
    assert ctrl_backend.chat_thread(tmp_path, "more") == first
    assert ctrl_backend.chat_thread(tmp_path, "more", True) != first
    assert ctrl_threads.latest_thread_id([{"ts": 1, "thread_id": "t-old"}, {"ts": 10**9, "thread_id": ""}]) == ""


def test_chat_keeps_up_to_four_files(tmp_path, monkeypatch):
    import base64
    import pytest
    monkeypatch.setattr(ctrl_backend, "claude_listening", lambda *a, **k: True)
    f = lambda n: {"name": f"{n}.txt", "data": base64.b64encode(n.encode()).decode()}
    ctrl_backend.chat(tmp_path, "claude", "hi", f("a"), files=[f("a"), f("b"), f("c")])
    sent = json.loads((tmp_path / "to_claude.jsonl").read_text())
    assert sent["text"].count("[attached file:") == 3
    assert len(list((tmp_path / "uploads").iterdir())) == 3
    with pytest.raises(ValueError, match="at most 4"):
        ctrl_backend.chat(tmp_path, "claude", "hi", files=[f(str(i)) for i in range(5)])


def test_follow_up_names_its_thread(tmp_path, monkeypatch):
    monkeypatch.setattr(ctrl_backend, "claude_listening", lambda *a, **k: True)
    monkeypatch.setattr(ctrl_backend, "messages", lambda *a, **k: [{"id": "a", "ts": 1e12, "thread_id": "t-latest"}])
    ctrl_backend.chat(tmp_path, "claude", "follow up", thread_id="t-older1")
    ctrl_backend.chat(tmp_path, "claude", "bad id", thread_id="../x y")
    rows = [json.loads(line) for line in (tmp_path / "to_claude.jsonl").read_text().splitlines()]
    assert rows[0]["thread_id"] == "t-older1" and rows[1]["thread_id"] == "t-latest"
