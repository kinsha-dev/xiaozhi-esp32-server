import tempfile
from pathlib import Path
from unittest import mock

from mac_app import app


def _run(locked):
    out = mock.Mock(stdout='"IOConsoleLocked" = ' + ("Yes" if locked else "No"))
    return mock.patch("subprocess.run", return_value=out)


def test_locked_mac_pushes_to_ntfy(monkeypatch):
    d = Path(tempfile.mkdtemp())
    (d / "ntfy_topic").write_text("vibi-topic")
    monkeypatch.setattr(app, "PUSH_DIR", d)
    with _run(True), mock.patch("urllib.request.urlopen") as op:
        app.notify("hi", "vibi")
    assert op.call_args[0][0].full_url == "https://ntfy.sh/vibi-topic"


def test_unlocked_mac_shows_nothing(monkeypatch):
    d = Path(tempfile.mkdtemp())
    (d / "ntfy_topic").write_text("vibi-topic")
    monkeypatch.setattr(app, "PUSH_DIR", d)
    with _run(False), mock.patch("urllib.request.urlopen") as op:
        app.notify("hi", "vibi")
    op.assert_not_called()
