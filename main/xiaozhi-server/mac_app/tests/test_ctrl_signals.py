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
