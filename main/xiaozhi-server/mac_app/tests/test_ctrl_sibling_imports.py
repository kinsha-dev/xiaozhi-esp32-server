import sys
from pathlib import Path

from mac_app import ctrl_backend


def test_a_loaded_module_can_import_its_sibling(tmp_path):
    data = tmp_path / "data"
    server = tmp_path / "server"
    data.mkdir()
    server.mkdir()
    (server / "sib_helper_xyz.py").write_text("VALUE = 7\n")
    (server / "main_mod.py").write_text("import sib_helper_xyz\nanswer = sib_helper_xyz.VALUE\n")
    try:
        mod = ctrl_backend._load_module("m_test", data, "NO_SUCH_ENV_VAR", "main_mod.py")
        assert mod.answer == 7
    finally:
        sys.path[:] = [p for p in sys.path if p != str(server)]
        sys.modules.pop("sib_helper_xyz", None)
