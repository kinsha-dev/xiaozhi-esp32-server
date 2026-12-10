"""Signal-flip alerts for Vibi Ctrl: when the Reader's VWAP/MVWAP/EMA crossover study (voice-note-box
server/chart_indicator.py) flips Short to Long or Long to Short on SOXL or SOXS, post one alert to the board.

Uses the last COMPLETED 5-minute bar so a bar still forming cannot flicker an alert. The first look at a symbol
only records its state. State lives in data/signal_watch.json."""
import contextlib
import fcntl
import json
import logging
import os
import re
import time
from pathlib import Path

SYMBOLS = ("SOXL", "SOXS")
INTERVAL = "5m"
BAR_S = 300
FILE = "signal_watch.json"
LOCK = ".signal_watch.lock"
SAVED = "chart_symbols.json"  # symbols saved in the Reader's Charts tab
_SYM = re.compile(r"^[A-Z]{1,5}([.\-][A-Z]{1,2})?$")

_log = logging.getLogger(__name__)


@contextlib.contextmanager
def _lock(data_dir: Path):
    Path(data_dir).mkdir(parents=True, exist_ok=True)
    with open(Path(data_dir) / LOCK, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _load(data_dir: Path) -> dict:
    try:
        raw = json.loads((Path(data_dir) / FILE).read_text())
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in raw.items() if isinstance(v, dict)} if isinstance(raw, dict) else {}


def _save(data_dir: Path, state: dict):
    p = Path(data_dir) / FILE
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    os.replace(tmp, p)


def watched(data_dir: Path) -> tuple:
    """SOXL and SOXS plus the symbols saved in the Reader's Charts tab (at most 10)."""
    try:
        raw = json.loads((Path(data_dir) / SAVED).read_text())
    except (OSError, ValueError):
        raw = []
    extra = [x for x in (raw if isinstance(raw, list) else []) if isinstance(x, str) and _SYM.match(x) and x not in SYMBOLS]
    return SYMBOLS + tuple(dict.fromkeys(extra))[:10]


def fetch_state(symbol: str, data_dir: Path, now: float | None = None) -> dict:
    """{signal, bar_t, close} for the last completed bar. Only the symbol is sent out (to Yahoo)."""
    from mac_app import ctrl_backend as be
    mod = be._load_module("vibi_chart_indicator", Path(data_dir), "VIBI_CHART_INDICATOR", "chart_indicator.py")
    if mod is None:
        raise RuntimeError("chart_indicator.py not found")
    return state_from(mod.chart(symbol, INTERVAL), now)


def state_from(chart: dict, now: float | None = None) -> dict:
    bars, long_ = chart["bars"], chart["ind"]["long"]
    i = len(bars) - 1
    if i > 0 and (now if now is not None else time.time()) < bars[i]["t"] + BAR_S:
        i -= 1  # the newest bar is still forming
    return {"signal": "Long" if long_[i] else "Short", "bar_t": bars[i]["t"], "close": bars[i]["c"]}


def message(symbol: str, old: str, new: dict) -> str:
    return f"{symbol} signal flipped {old} to {new['signal']} (5 min bar, close {new['close']:.2f})"


def post_alert(data_dir: Path, text: str):
    from mac_app import ctrl_tickers
    ctrl_tickers.post_alert(data_dir, text)


def tick(data_dir: Path, fetch=None, post=post_alert, now: float | None = None, symbols=None) -> list:
    """One pass. Returns the alert texts it posted. A failed fetch leaves that symbol's state alone."""
    data_dir = Path(data_dir)
    fetch = fetch or (lambda s: fetch_state(s, data_dir, now))
    symbols = symbols or watched(data_dir)
    fired = []
    for sym in symbols:
        try:
            cur = fetch(sym)
        except Exception as e:
            _log.warning("signal %s: fetch failed: %s", sym, e)
            continue
        with _lock(data_dir):
            state = _load(data_dir)
            old = (state.get(sym) or {}).get("signal")
            state[sym] = cur
            _save(data_dir, state)
        if old and old != cur["signal"]:
            text = message(sym, old, cur)
            try:
                post(data_dir, text)
                fired.append(text)
            except Exception:
                pass
    return fired
