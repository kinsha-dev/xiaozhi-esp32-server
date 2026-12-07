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
