import asyncio
import logging
from types import SimpleNamespace

import pytest

from core.utils import neudecide_router as nr


class _Log:
    def bind(self, **_):
        return logging.getLogger("t")


def _conn():
    fns = [
        {"type": "function", "function": {"name": "find_book", "description": "d", "parameters": {
            "type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
        {"type": "function", "function": {"name": "computer_use", "description": "d", "parameters": {"type": "object", "properties": {}}}},
    ]
    return SimpleNamespace(logger=_Log(), func_handler=SimpleNamespace(get_functions=lambda: fns))


@pytest.fixture(autouse=True)
def flag(tmp_path, monkeypatch):
    monkeypatch.setenv("VOICE_BOX_DATA", str(tmp_path))
    nr._state.update(model=None, dead=False)
    return tmp_path


def test_flag_toggles_without_restart():
    assert not nr.enabled()
    assert nr.set_enabled(True) and nr.enabled()
    assert not nr.set_enabled(False)


def test_risky_tools_are_never_offered():
    names = [s["name"] for s in nr.tool_schemas(_conn())]
    assert names == ["find_book"]


def test_valid_call_checks_name_arguments_and_required():
    schemas = nr.tool_schemas(_conn())
    assert nr.valid_call({"name": "find_book", "arguments": {"query": "dune"}}, schemas)
    assert not nr.valid_call({"name": "find_book", "arguments": {}}, schemas)  # required missing
    assert not nr.valid_call({"name": "find_book", "arguments": {"query": "x", "evil": 1}}, schemas)
    assert not nr.valid_call({"name": "computer_use", "arguments": {}}, schemas)  # not offered
    assert not nr.valid_call({"name": "nope"}, schemas)


def test_route_returns_call_only_when_on_and_valid(monkeypatch):
    monkeypatch.setattr(nr, "decide", lambda pcm, schemas, model=None: [{"name": "find_book", "arguments": {"query": "dune"}}])
    assert asyncio.run(nr.route(_conn(), b"\0\0" * 100)) is None  # flag off
    nr.set_enabled(True)
    assert asyncio.run(nr.route(_conn(), b"\0\0" * 100)) == {"name": "find_book", "arguments": {"query": "dune"}}
    assert asyncio.run(nr.route(_conn(), None)) is None


def test_route_falls_back_on_empty_multi_or_unsafe(monkeypatch):
    nr.set_enabled(True)
    for result in ([], [{"name": "computer_use", "arguments": {}}],
                   [{"name": "find_book", "arguments": {"query": "a"}}, {"name": "find_book", "arguments": {"query": "b"}}]):
        monkeypatch.setattr(nr, "decide", lambda pcm, schemas, model=None, r=result: r)
        assert asyncio.run(nr.route(_conn(), b"\0\0" * 100)) is None


def test_gated_model_disables_layer_quietly(monkeypatch):
    nr.set_enabled(True)

    def boom(*a, **k):
        raise OSError("401 Client Error: gated repo")
    monkeypatch.setattr(nr, "decide", boom)
    assert asyncio.run(nr.route(_conn(), b"\0\0" * 100)) is None
    assert nr._state["dead"]
