import json

from core.utils import task_catalog


def test_block_lists_enabled_tasks_with_purpose(tmp_path):
    (tmp_path / "harness").mkdir()
    (tmp_path / "harness" / "site_pdf.py").write_text('"""Read a site and save it as a PDF.\nMore."""\n')
    (tmp_path / "tasks.json").write_text(json.dumps({"tasks": [
        {"name": "site to pdf", "enabled": True, "steps": [{"action": "harness", "name": "site_pdf.py"}]},
        {"name": "off one", "enabled": False, "steps": []},
        {"name": "plain", "steps": [{"action": "speak", "text": "hi"}]}]}))
    out = task_catalog.block(tmp_path)
    assert "- site to pdf: Read a site and save it as a PDF." in out and "- plain" in out and "off one" not in out
    assert "run_task" in out


def test_block_is_empty_without_tasks(tmp_path):
    assert task_catalog.block(tmp_path) == ""


def test_prompt_manager_replaces_old_copy(tmp_path, monkeypatch):
    from core.utils.prompt_manager import PromptManager
    (tmp_path / "tasks.json").write_text(json.dumps({"tasks": [{"name": "alpha", "steps": []}]}))
    monkeypatch.setenv("VOICE_BOX_DATA", str(tmp_path))
    pm = PromptManager.__new__(PromptManager)
    import logging
    class L:  # minimal logger stand-in
        def bind(self, **k): return logging.getLogger("t")
    pm.logger = L()
    once = pm._with_tasks("base")
    twice = pm._with_tasks(once)
    assert once == twice and once.startswith("base") and once.count("SAVED VIBI TASKS") == 1 and "- alpha" in once
