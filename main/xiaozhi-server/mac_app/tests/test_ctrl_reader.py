"""The reader link inside Vibi Ctrl: served only with Ctrl's token, remote only after sign-in."""
import json
import os
from pathlib import Path

import pytest

from mac_app.ctrl import CtrlPanel

VOICE_BOX = Path(os.environ.get("VOICE_BOX_ROOT", Path.home() / "esp" / "voice-note-box"))
READER = Path(os.environ.get("VIBI_READER", VOICE_BOX / "server" / "reader_http.py"))

pytestmark = pytest.mark.skipif(not READER.exists(), reason="voice box reader not here")


@pytest.fixture
def panel(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBI_READER", str(READER))
    return CtrlPanel(tmp_path, tmp_path, lambda text: True)


def test_page_needs_the_token_and_carries_it(panel):
    assert panel.handle("GET", "/reader", {})[0] == 403
    code, ctype, data = panel.handle("GET", "/reader", {"t": panel.token})
    assert (code, ctype) == (200, "text/html")
    assert panel.token.encode() in data and b"__READER_TOKEN__" not in data


def test_document_round_trip(panel):
    q = {"t": panel.token}
    doc = json.dumps({"title": "T", "pages": ["one", "two"]}).encode()
    assert panel.handle("POST", "/reader/api/document", q, doc)[0] == 200
    got = json.loads(panel.handle("GET", "/reader/api/page", {**q, "full": "1"})[2])
    assert got["pages"] == ["one", "two"]


def test_remote_without_sign_in_gets_nothing(panel):
    code, _, data, _ = panel.handle_remote("GET", "/reader/api/page", {}, {"Host": "x.trycloudflare.com"})
    assert code == 401 and b"pages" not in data
