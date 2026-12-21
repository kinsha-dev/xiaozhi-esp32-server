from pathlib import Path

from mac_app import ctrl_signals as sig


def chart(longs, last_t=1000):
    n = len(longs)
    bars = [{"t": last_t - (n - 1 - i) * 300, "c": 10.0 + i} for i in range(n)]
    return {"bars": bars, "ind": {"long": longs}}


def test_state_uses_last_completed_bar():
    c = chart([False, False, True], last_t=1000)
    assert sig.state_from(c, now=1100)["signal"] == "Short"  # last bar still forming: use the one before
    assert sig.state_from(c, now=1300)["signal"] == "Long"  # it has closed


def test_supertrend_state_comes_from_the_same_bar():
    c = chart([False, False, True], last_t=1000)
    assert "trend" not in sig.state_from(c, now=1300)  # an older chart_indicator.py
    c["ind"].update(st=[None, 9.0, 9.5], st_up=[True, True, False])
    assert sig.state_from(c, now=1100)["trend"] == "Long"
    assert sig.state_from(c, now=1300)["trend"] == "Short"
    c["ind"]["st"] = [None] * 3  # too few bars for a Supertrend
    assert "trend" not in sig.state_from(c, now=1300)


def test_supertrend_turns_alert_and_say_if_the_signal_agrees(tmp_path):
    now = {}
    posted = []
    def look(signal, trend=None):
        now.clear()
        now.update({"signal": signal, "bar_t": 1, "close": 47.5}, **({"trend": trend} if trend else {}))
        sig.tick(tmp_path, fetch=lambda s: dict(now), post=lambda d, t: posted.append(t), symbols=("SOXL",))
        out = posted[:]
        posted.clear()
        return out
    sig._save(tmp_path, {"SOXL": {"signal": "Short", "bar_t": 0, "close": 1.0}})  # saved before Supertrend existed
    assert look("Short", "Short") == []
    assert look("Short", "Long") == ["SOXL Supertrend turned up: Buy (5 min bar, close 47.50). The signal is Short, so they do not agree."]
    assert look("Long", "Long") == ["SOXL signal flipped Short to Long (5 min bar, close 47.50). Supertrend is up, so it agrees."]
    assert look("Long", "Long") == []
    assert look("Long") == []  # no Supertrend this time: the last one is kept
    assert look("Short", "Short") == ["SOXL signal flipped Long to Short (5 min bar, close 47.50). Supertrend just turned down, so it agrees."]
    assert look("Long", "Short") == ["SOXL signal flipped Short to Long (5 min bar, close 47.50). Supertrend is down, so it does not agree."]


def test_only_supertrend_turns_go_to_the_phone(tmp_path):
    sent, now = [], {}
    def look(signal, trend):
        now.update(signal=signal, trend=trend, bar_t=1, close=47.5)
        sig.tick(tmp_path, fetch=lambda s: dict(now), post=lambda d, t: None,
                 phone=lambda d, title, text, up: sent.append((title, up)), symbols=("SOXL",))
    look("Short", "Short")  # first look
    look("Long", "Short")  # crossover only: board, not phone
    look("Long", "Long")
    look("Long", "Short")
    assert sent == [("SOXL Supertrend Buy", True), ("SOXL Supertrend Sell", False)]


def test_phone_push_needs_a_private_topic(tmp_path):
    seen = []
    class R:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
    opener = lambda req, timeout, context: (seen.append((req, context)), R())[1]
    assert sig.send_phone(tmp_path, "t", "x", True, urlopen=opener) is False  # no file: off
    (tmp_path / "phone_alerts.json").write_text('{"ntfy_topic": "short"}')
    assert sig.send_phone(tmp_path, "t", "x", True, urlopen=opener) is False  # too easy to guess
    (tmp_path / "phone_alerts.json").write_text('{"ntfy_topic": "vibi-abcdefghijklmnop"}')
    assert sig.send_phone(tmp_path, "SOXL Supertrend Buy", "SOXL turned up", True, urlopen=opener) is True
    ((req, tls),) = seen
    assert tls.check_hostname  # certificates are checked
    assert req.full_url == "https://ntfy.sh/vibi-abcdefghijklmnop" and req.data == b"SOXL turned up"
    assert req.get_header("Title") == "SOXL Supertrend Buy" and req.get_header("Tags") == "green_circle"
    def down(req, timeout, context):
        raise OSError("offline")
    assert sig.send_phone(tmp_path, "t", "x", False, urlopen=down) is False


def test_first_look_records_without_alert(tmp_path):
    posted = []
    out = sig.tick(tmp_path, fetch=lambda s: {"signal": "Long", "bar_t": 1, "close": 5.0}, post=lambda d, t: posted.append(t))
    assert out == [] and posted == []
    assert set(sig._load(tmp_path)) == {"SOXL", "SOXS"}


def test_flip_alerts_once_each_way(tmp_path):
    seq = {"v": "Short"}
    f = lambda s: {"signal": seq["v"], "bar_t": 1, "close": 47.5}
    posted = []
    post = lambda d, t: posted.append(t)
    sig.tick(tmp_path, fetch=f, post=post, symbols=("SOXS",))
    sig.tick(tmp_path, fetch=f, post=post, symbols=("SOXS",))  # no change, no alert
    assert posted == []
    seq["v"] = "Long"
    sig.tick(tmp_path, fetch=f, post=post, symbols=("SOXS",))
    sig.tick(tmp_path, fetch=f, post=post, symbols=("SOXS",))  # still Long, no repeat
    seq["v"] = "Short"
    sig.tick(tmp_path, fetch=f, post=post, symbols=("SOXS",))
    assert posted == ["SOXS signal flipped Short to Long (5 min bar, close 47.50)",
                      "SOXS signal flipped Long to Short (5 min bar, close 47.50)"]


def test_failed_fetch_keeps_state_and_other_symbols_run(tmp_path):
    sig._save(tmp_path, {"SOXL": {"signal": "Short"}})
    def f(s):
        if s == "SOXL":
            raise OSError("down")
        return {"signal": "Long", "bar_t": 1, "close": 1.0}
    out = sig.tick(tmp_path, fetch=f, post=lambda d, t: None)
    assert out == [] and sig._load(tmp_path)["SOXL"]["signal"] == "Short"
    assert sig._load(tmp_path)["SOXS"]["signal"] == "Long"


def test_post_failure_does_not_crash(tmp_path):
    sig._save(tmp_path, {"SOXL": {"signal": "Short"}})
    def boom(d, t):
        raise OSError("board down")
    assert sig.tick(tmp_path, fetch=lambda s: {"signal": "Long", "bar_t": 1, "close": 1.0}, post=boom, symbols=("SOXL",)) == []


def test_loop_runs_signal_check():
    assert "ctrl_signals.tick(data_dir)" in (Path(__file__).parents[1] / "ctrl_tickers.py").read_text()


def test_saved_symbols_are_watched(tmp_path):
    assert sig.watched(tmp_path) == ("SOXL", "SOXS")
    (tmp_path / "chart_symbols.json").write_text('["MU", "SOXL", "bad sym", "NVDA"]')
    assert sig.watched(tmp_path) == ("SOXL", "SOXS", "MU", "NVDA")
    out = sig.tick(tmp_path, fetch=lambda s: {"signal": "Long", "bar_t": 1, "close": 1.0}, post=lambda d, t: None)
    assert set(sig._load(tmp_path)) == {"SOXL", "SOXS", "MU", "NVDA"} and out == []
