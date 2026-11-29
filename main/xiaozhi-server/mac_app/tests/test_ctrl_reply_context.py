from mac_app import ctrl_backend as be
from mac_app import ctrl_threads


def row(i, source, direction, body, **more):
    return {"id": str(i), "ts": i, "time": f"10:0{i}", "type": "claude", "source": source, "direction": direction,
            "body": body, **more}


ROWS = [row(1, "Claude", "from", "plan my week"), row(2, "Claude", "to", "Monday is free."),
        row(3, "Claude", "to", "Shall I book the dentist?")]
REPLY = "Replying to Claude (10:03):\n> Shall I book the dentist?\nyes, Monday"


def test_reply_gets_the_earlier_chat_oldest_first():
    assert ctrl_threads.earlier(ROWS, REPLY, 9) == (ctrl_threads.EARLIER + "\n[10:01] You: plan my week\n"
                                                    "[10:02] Claude: Monday is free.\n"
                                                    "[10:03] Claude: Shall I book the dentist?")


def test_context_is_not_shown_as_what_was_typed():
    assert ctrl_threads.parse_reply(REPLY + "\n\n" + ctrl_threads.earlier(ROWS, REPLY, 9))[3] == "yes, Monday"


def test_long_history_is_cut_from_the_oldest_end():
    rows = [row(i, "Claude", "to", f"{i} " + "x" * 900) for i in range(1, 10)]
    got = ctrl_threads.earlier(rows, "Replying to Claude (10:09):\n> 9 xxx\nok", 20)
    assert len(got) <= ctrl_threads.EARLIER_LIMIT + len(ctrl_threads.EARLIER) + 1
    assert "[10:09]" in got and "[10:03]" not in got


def test_claude_message_carries_it_and_a_new_message_does_not(tmp_path, monkeypatch):
    monkeypatch.setattr(be, "messages", lambda *a, **k: ROWS)
    monkeypatch.setattr(be, "claude_listening", lambda: True)
    be.chat(tmp_path, "claude", REPLY)
    be.chat(tmp_path, "claude", "hello")
    first, second = (tmp_path / "to_claude.jsonl").read_text().splitlines()
    assert "Monday is free." in first and ctrl_threads.EARLIER not in second
