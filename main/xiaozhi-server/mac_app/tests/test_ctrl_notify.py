"""Bell notifications and ticker price watches for Vibi Ctrl."""
import json
import sys
import types
from pathlib import Path
from unittest import mock

import pytest

# ctrl.py imports passkeys → webauthn; keep tests runnable without that optional dep
if "webauthn" not in sys.modules:
    _w = types.ModuleType("webauthn")
    _w.helpers = types.ModuleType("webauthn.helpers")
    _w.helpers.structs = types.ModuleType("webauthn.helpers.structs")
    for name in ("generate_authentication_options", "generate_registration_options", "options_to_json",
                 "verify_authentication_response", "verify_registration_response"):
        setattr(_w, name, mock.Mock())
    sys.modules["webauthn"] = _w
    sys.modules["webauthn.helpers"] = _w.helpers
    sys.modules["webauthn.helpers.structs"] = _w.helpers.structs
    for name in ("AuthenticatorSelectionCriteria", "PublicKeyCredentialDescriptor", "ResidentKeyRequirement",
                 "UserVerificationRequirement"):
        setattr(_w.helpers.structs, name, type(name, (), {}))

from mac_app import ctrl_tickers as tk
from mac_app.ctrl import CtrlPanel

APP = Path(__file__).parents[1]
HTML = (APP / "ctrl_ui" / "index.html").read_text()


def test_ui_has_bell_button():
    assert 'id="bell"' in HTML and "bellN" in HTML and "bellDrop" in HTML


@pytest.mark.parametrize("sym", ["NVDA", "BRK.B", "BRK-B", "ES=F", "^GSPC", "BTC-USD", "A"])
def test_valid_symbols(sym):
    assert tk.valid_symbol(sym) == sym


@pytest.mark.parametrize("sym", ["", "nvda", "TOOLONG", "BRK.BBB", "1", "AA=USD", "^A", "btc-usd", "NVD A"])
def test_invalid_symbols(sym):
    assert tk.valid_symbol(sym) is None


@pytest.mark.parametrize("v", [1, 0.5, 200.0, 1e6])
def test_valid_values(v):
    assert tk.valid_value(v) == float(v)


@pytest.mark.parametrize("v", [0, -1, float("nan"), float("inf"), "x", None, ""])
def test_invalid_values(v):
    assert tk.valid_value(v) is None


SYMS20 = ["AAPL", "MSFT", "GOOG", "AMZN", "META", "TSLA", "NVDA", "AMD", "INTC", "IBM",
          "ORCL", "CRM", "ADBE", "NFLX", "PYPL", "SQ", "SHOP", "UBER", "LYFT", "SNAP"]


def test_add_remove_persist_atomic_mode_and_cap(tmp_path):
    w = tk.add(tmp_path, "NVDA", "above", 200)
    assert w["symbol"] == "NVDA" and w["cond"] == "above" and w["value"] == 200.0
    path = tmp_path / "ticker_watch.json"
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert [x["symbol"] for x in tk.list_watches(tmp_path)] == ["NVDA"]
    tk.remove(tmp_path, w["id"])
    assert tk.list_watches(tmp_path) == []
    for i, sym in enumerate(SYMS20):
        tk.add(tmp_path, sym, "above", 10 + i)
    with pytest.raises(ValueError, match="20"):
        tk.add(tmp_path, "COST", "above", 1)


def test_add_rejects_bad_input(tmp_path):
    with pytest.raises(ValueError):
        tk.add(tmp_path, "TOOLONG", "above", 1)
    with pytest.raises(ValueError):
        tk.add(tmp_path, "NVDA", "sideways", 1)
    with pytest.raises(ValueError):
        tk.add(tmp_path, "NVDA", "above", 0)


def test_above_fires_once_and_rearms(tmp_path):
    w = {"id": "1", "symbol": "NVDA", "cond": "above", "value": 200.0, "armed": True}
    fired, w2, msg = tk.evaluate(w, 201.3, 190.0)
    assert fired and not w2["armed"] and msg == "NVDA is 201.30, above your 200"
    fired, w3, msg = tk.evaluate(w2, 205.0, 190.0)
    assert not fired and msg is None and not w3["armed"]
    fired, w4, msg = tk.evaluate(w3, 199.0, 190.0)
    assert not fired and w4["armed"]
    fired, w5, msg = tk.evaluate(w4, 200.0, 190.0)
    assert fired and not w5["armed"] and "above your 200" in msg


def test_below_fires_once_and_rearms():
    w = {"id": "1", "symbol": "NVDA", "cond": "below", "value": 100.0, "armed": True}
    fired, w2, msg = tk.evaluate(w, 99.5, 110.0)
    assert fired and not w2["armed"] and msg == "NVDA is 99.50, below your 100"
    fired, w3, _ = tk.evaluate(w2, 90.0, 110.0)
    assert not fired and not w3["armed"]
    fired, w4, _ = tk.evaluate(w3, 101.0, 110.0)
    assert not fired and w4["armed"]
    fired, w5, msg = tk.evaluate(w4, 100.0, 110.0)
    assert fired and "below your 100" in msg


def test_pct_fires_at_most_once_per_day():
    w = {"id": "1", "symbol": "NVDA", "cond": "pct", "value": 2.0, "fired_day": None}
    day = "2026-03-09"
    fired, w2, msg = tk.evaluate(w, 102.0, 100.0, day=day)
    assert fired and w2["fired_day"] == day and "moved" in msg and "2" in msg
    fired, w3, _ = tk.evaluate(w2, 110.0, 100.0, day=day)
    assert not fired and w3["fired_day"] == day
    fired, w4, msg = tk.evaluate(w3, 110.0, 100.0, day="2026-03-10")
    assert fired and w4["fired_day"] == "2026-03-10"


def test_pct_does_not_fire_under_threshold():
    w = {"id": "1", "symbol": "NVDA", "cond": "pct", "value": 5.0, "fired_day": None}
    fired, w2, msg = tk.evaluate(w, 103.0, 100.0, day="2026-03-09")
    assert not fired and msg is None and w2["fired_day"] is None


def test_tick_posts_and_saves_no_network_when_empty(tmp_path):
    posts, fetches = [], []

    def fetch(sym):
        fetches.append(sym)
        return 201.3, 190.0

    def post(data_dir, text):
        posts.append(text)

    assert tk.tick(tmp_path, fetch=fetch, post=post) == []
    assert fetches == [] and posts == []
    tk.add(tmp_path, "NVDA", "above", 200)
    out = tk.tick(tmp_path, fetch=fetch, post=post)
    assert fetches == ["NVDA"] and posts == ["NVDA is 201.30, above your 200"] and out == posts
    assert tk.list_watches(tmp_path)[0]["armed"] is False
    posts.clear()
    fetches.clear()
    tk.tick(tmp_path, fetch=lambda s: (205.0, 190.0), post=post)
    assert posts == []  # still above, not re-armed


def test_tick_ignores_fetch_errors(tmp_path):
    tk.add(tmp_path, "NVDA", "above", 200)
    posts = []
    tk.tick(tmp_path, fetch=lambda s: (_ for _ in ()).throw(OSError("net")), post=lambda *a: posts.append(a))
    assert posts == [] and tk.list_watches(tmp_path)[0]["armed"] is True


def test_routes_auth_list_add_remove(tmp_path):
    p = CtrlPanel(tmp_path, tmp_path, lambda t: True)
    assert p.handle("GET", "/api/tickers", {})[0] == 403
    code, _, body = p.handle("GET", "/api/tickers", {"t": p.token})
    assert code == 200 and json.loads(body) == {"watches": []}
    code, _, body = p.handle("POST", "/api/tickers", {"t": p.token},
                             {"op": "add", "symbol": "NVDA", "cond": "above", "value": 200})
    assert code == 200
    w = json.loads(body)["watch"]
    assert w["symbol"] == "NVDA"
    code, _, body = p.handle("GET", "/api/tickers", {"t": p.token})
    assert [x["symbol"] for x in json.loads(body)["watches"]] == ["NVDA"]
    code, _, body = p.handle("POST", "/api/tickers", {"t": p.token}, {"op": "remove", "id": w["id"]})
    assert code == 200 and json.loads(body)["watches"] == []
    code, _, body = p.handle("POST", "/api/tickers", {"t": p.token}, {"op": "add", "symbol": "TOOLONG", "cond": "above", "value": 1})
    assert code == 400 and "error" in json.loads(body)


def test_ticker_message_type():
    from mac_app import ctrl_backend as be
    assert be.message_type({"source": "Ticker", "channel": "alerts"}) == "alerts"


def test_parse_chart_uses_premarket_bar_not_stale_regular_price():
    from mac_app import ctrl_tickers as t
    data = {"chart": {"result": [{"meta": {"regularMarketPrice": 53.51, "chartPreviousClose": 52.44,
                                           "currentTradingPeriod": {"regular": {"start": 1000, "end": 2000}}},
                                  "timestamp": [100, 200, 300],
                                  "indicators": {"quote": [{"close": [55.0, 56.58, None]}]}}]}}
    assert t.parse_chart(data) == (56.58, 53.51)
    live = {"chart": {"result": [{"meta": {"regularMarketPrice": 57.0, "chartPreviousClose": 53.51,
                                           "currentTradingPeriod": {"regular": {"start": 1000, "end": 2000}}},
                                  "timestamp": [1100], "indicators": {"quote": [{"close": [57.0]}]}}]}}
    assert t.parse_chart(live) == (57.0, 53.51)
    assert t.parse_chart({"chart": {"result": [{"meta": {"regularMarketPrice": 5.0}}]}}) == (5.0, 0.0)


def test_ticker_watcher_starts_at_app_launch():
    from pathlib import Path
    src = (Path(__file__).parents[1] / "app.py").read_text(encoding="utf-8")
    assert "ctrl_tickers.start_watcher(ctl.cfg.data_dir)" in src
