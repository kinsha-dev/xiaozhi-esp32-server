import types
from pathlib import Path

from mac_app import ctrl_backend as be


def board(calls):
    return types.SimpleNamespace(post_message=lambda text, d, **kw: calls.append((text, kw)))


def run_sync(monkeypatch, tmp_path, runner, text="what is in this repo"):
    calls = []
    monkeypatch.setattr(be.threading, "Thread", lambda target, **kw: types.SimpleNamespace(start=target))
    monkeypatch.setattr(be, "cursor_cli_binary", lambda: "/bin/cursor-agent")
    be._run_cursor_cli_async(tmp_path, board(calls), text, "t-1", mask=lambda t: t.replace("SECRET", "***"), run=runner)
    return calls


def test_answer_is_filed_as_cursor_cli(monkeypatch, tmp_path):
    seen = {}

    def runner(cmd, **kw):
        seen["cmd"], seen["kw"] = cmd, kw
        return types.SimpleNamespace(returncode=0, stdout="It is a voice box.\n", stderr="")
    calls = run_sync(monkeypatch, tmp_path, runner, "explain SECRET")
    assert "--force" not in seen["cmd"] and "-p" in seen["cmd"]
    assert seen["cmd"][-1] == "explain ***"
    assert seen["kw"]["cwd"] == str(tmp_path / "cursor_cli")
    text, kw = calls[0]
    assert kw["source"] == "Cursor CLI" and kw["status"] == "done" and "It is a voice box." in text


def test_failure_is_reported(monkeypatch, tmp_path):
    calls = run_sync(monkeypatch, tmp_path, lambda cmd, **kw: types.SimpleNamespace(returncode=1, stdout="", stderr="auth needed"))
    assert calls[0][1]["status"] == "failed" and "auth needed" in calls[0][0]


def test_exception_does_not_crash(monkeypatch, tmp_path):
    def boom(cmd, **kw):
        raise OSError("gone")
    assert run_sync(monkeypatch, tmp_path, boom)[0][1]["status"] == "failed"


def test_chat_target_and_picker(monkeypatch, tmp_path):
    assert "cursorcli" in be.CHAT_TARGETS
    assert be._SOURCE_TYPES["Cursor CLI"] == "cursor"
    src = (Path(be.__file__).parent / "ctrl_ui" / "index.html").read_text()
    assert src.count('{label:"Cursor (CLI)",value:"cursorcli"}') == 3
