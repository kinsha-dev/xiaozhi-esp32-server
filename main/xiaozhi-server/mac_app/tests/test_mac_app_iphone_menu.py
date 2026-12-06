import subprocess
from types import SimpleNamespace

from mac_app import app


def test_menu_opens_iphone_mirroring():
    calls = []
    ok = app.open_iphone_mirroring(lambda cmd, **kw: calls.append(cmd) or SimpleNamespace(returncode=0))
    assert ok and calls == [["open", "-a", "iPhone Mirroring"]]


def test_menu_reports_failure_without_raising():
    def boom(cmd, **kw):
        raise OSError("no open")
    assert app.open_iphone_mirroring(boom) is False
    assert app.open_iphone_mirroring(lambda cmd, **kw: SimpleNamespace(returncode=1)) is False
