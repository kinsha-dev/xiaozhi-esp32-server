"""Signal-flip alerts for Vibi Ctrl: when the Reader's VWAP/MVWAP/EMA crossover study (voice-note-box
server/chart_indicator.py) flips Short to Long or Long to Short on SOXL or SOXS, or its Supertrend turns, post one alert to the board.
Each alert says whether the other one agrees: Supertrend is there to confirm the crossover.

Uses the last COMPLETED 5-minute bar so a bar still forming cannot flicker an alert. The first look at a symbol
only records its state. State lives in data/signal_watch.json.

Supertrend turns also go to the iPhone through ntfy (the ntfy app subscribed to a private topic), but only when
data/phone_alerts.json names that topic. Only the alert text leaves the Mac, to ntfy.sh."""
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
PHONE = "phone_alerts.json"  # {"ntfy_topic": "..."}; no file, no phone alerts
NTFY = "https://ntfy.sh/"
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
    """{signal, trend, bar_t, close} for the last completed bar. Only the symbol is sent out (to Yahoo)."""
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
    out = {"signal": "Long" if long_[i] else "Short", "bar_t": bars[i]["t"], "close": bars[i]["c"]}
    st = chart["ind"].get("st")  # missing with an older chart_indicator.py
    if st and st[i] is not None:
        out["trend"] = "Long" if chart["ind"]["st_up"][i] else "Short"
    return out


def message(symbol: str, old: dict, new: dict) -> str:
    """What changed since `old`, as one line; "" for nothing. Something not seen before is not a change."""
    sig, trend = new["signal"], new.get("trend")
    flipped = bool(old.get("signal")) and old["signal"] != sig
    turned = bool(old.get("trend") and trend) and old["trend"] != trend
    bar = f"(5 min bar, close {new['close']:.2f})"
    way = "up" if trend == "Long" else "down"
    if flipped:
        text = f"{symbol} signal flipped {old['signal']} to {sig} {bar}"
        if trend:
            text += f". Supertrend {'just turned' if turned else 'is'} {way}, so it {'agrees' if trend == sig else 'does not agree'}."
        return text
    if turned:
        return (f"{symbol} Supertrend turned {way}: {'Buy' if trend == 'Long' else 'Sell'} {bar}. "
                f"The signal is {sig}, so {'they agree' if trend == sig else 'they do not agree'}.")
    return ""


def post_alert(data_dir: Path, text: str):
    from mac_app import ctrl_tickers
    ctrl_tickers.post_alert(data_dir, text)


def phone_topic(data_dir: Path) -> str | None:
    try:
        t = json.loads((Path(data_dir) / PHONE).read_text()).get("ntfy_topic")
    except (OSError, ValueError, AttributeError):
        return None
    return t if isinstance(t, str) and re.fullmatch(r"[A-Za-z0-9_-]{16,64}", t) else None


def send_phone(data_dir: Path, title: str, text: str, up: bool, urlopen=None) -> bool:
    """One ntfy push to the iPhone. False when phone alerts are off or the push failed."""
    import ssl
    import urllib.request
    topic = phone_topic(data_dir)
    if not topic:
        return False
    req = urllib.request.Request(NTFY + topic, data=text.encode(), method="POST", headers={
        "Title": title, "Priority": "high", "Tags": "green_circle" if up else "red_circle"})
    try:
        import certifi  # this Python has no system certificates of its own
        tls = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        tls = ssl.create_default_context()
    try:
        with (urlopen or urllib.request.urlopen)(req, timeout=10, context=tls) as r:
            return 200 <= r.status < 300
    except Exception as e:
        _log.warning("phone alert failed: %s", type(e).__name__)
        return False


def tick(data_dir: Path, fetch=None, post=post_alert, phone=send_phone, now: float | None = None, symbols=None) -> list:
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
            old = state.get(sym) or {}
            # no Supertrend this time: keep the last one, so a turn is not missed
            state[sym] = {**({"trend": old["trend"]} if old.get("trend") else {}), **cur}
            _save(data_dir, state)
        text = message(sym, old, cur)
        trend = cur.get("trend")
        if text and old.get("trend") and trend and old["trend"] != trend:
            phone(data_dir, f"{sym} Supertrend {'Buy' if trend == 'Long' else 'Sell'}", text, trend == "Long")
        if text:
            try:
                post(data_dir, text)
                fired.append(text)
            except Exception:
                pass
    return fired
