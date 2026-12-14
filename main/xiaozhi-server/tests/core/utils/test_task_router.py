import json
from core.utils import task_router


def _data(tmp_path, tasks):
    (tmp_path / "tasks.json").write_text(json.dumps({"tasks": tasks}))
    return tmp_path


def test_name_then_input(tmp_path):
    d = _data(tmp_path, [{"name": "x post to digest"}, {"name": "x digest morning"}])
    assert task_router.match("x post to digest https://x.com/a/status/1?s=20", d) == ("x post to digest", "https://x.com/a/status/1?s=20")


def test_longest_name_wins_and_lead_words(tmp_path):
    d = _data(tmp_path, [{"name": "x post"}, {"name": "x post to digest"}])
    assert task_router.match("Please run X post to digest, https://x.com/a", d) == ("x post to digest", "https://x.com/a")


def test_word_boundary_disabled_and_none(tmp_path):
    d = _data(tmp_path, [{"name": "latest news"}, {"name": "role lookup", "enabled": False}])
    assert task_router.match("latest newsletter please", d) is None
    assert task_router.match("role lookup security", d) is None
    assert task_router.match("latest news", d) == ("latest news", "")
    assert task_router.match("", d) is None
