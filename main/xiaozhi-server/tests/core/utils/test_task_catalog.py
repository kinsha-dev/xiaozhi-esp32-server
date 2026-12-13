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
