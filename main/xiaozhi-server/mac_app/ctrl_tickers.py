"""Ticker price watches for Vibi Ctrl: store, poll Yahoo, fire alerts onto the message board."""
import contextlib
import fcntl
import json
import logging
import math
import os
import re
import ssl
import threading
import uuid
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

SYMBOL_RE = re.compile(r"^[A-Z]{1,5}([.\-][A-Z]{1,2})?(=F)?$|^\^[A-Z]{2,6}$|^[A-Z]{2,6}-USD$")
CONDS = ("above", "below", "pct")
MAX_WATCHES = 20
FILE = "ticker_watch.json"
LOCK = ".ticker_watch.lock"
POLL_S = 60
UA = "Mozilla/5.0 (compatible; VibiCtrl/1.0)"
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/"

_log = logging.getLogger(__name__)
_stop = threading.Event()
_thread = None


def valid_symbol(s) -> str | None:
    s = str(s or "").strip()
    return s if SYMBOL_RE.match(s) else None


def valid_value(v):
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(n) or n <= 0:
        return None
    return n


def _path(data_dir: Path) -> Path:
    return Path(data_dir) / FILE


@contextlib.contextmanager
def _lock(data_dir: Path):
    Path(data_dir).mkdir(parents=True, exist_ok=True)
    with open(Path(data_dir) / LOCK, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _load(data_dir: Path) -> list:
    try:
        raw = json.loads(_path(data_dir).read_text())
        watches = raw.get("watches", raw) if isinstance(raw, dict) else raw
        return [w for w in watches if isinstance(w, dict)]
    except (OSError, ValueError, TypeError):
        return []


def _save(data_dir: Path, watches: list):
    path = _path(data_dir)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump({"watches": watches}, fh)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def list_watches(data_dir: Path) -> list:
    with _lock(data_dir):
        return _load(data_dir)


def add(data_dir: Path, symbol: str, cond: str, value) -> dict:
    sym = valid_symbol(str(symbol or "").strip().upper())
    if not sym:
        raise ValueError("bad symbol")
    cond = str(cond or "").strip().lower()
    if cond not in CONDS:
        raise ValueError("cond must be above, below or pct")
    val = valid_value(value)
    if val is None:
        raise ValueError("value must be a finite positive number")
    with _lock(data_dir):
        watches = _load(data_dir)
        if len(watches) >= MAX_WATCHES:
            raise ValueError(f"at most {MAX_WATCHES} watches")
        w = {"id": uuid.uuid4().hex[:8], "symbol": sym, "cond": cond, "value": val,
             "armed": True, "fired_day": None}
        watches.append(w)
        _save(data_dir, watches)
        return w


def remove(data_dir: Path, id_: str) -> list:
    with _lock(data_dir):
        watches = [w for w in _load(data_dir) if str(w.get("id")) != str(id_)]
        _save(data_dir, watches)
        return watches


def op(data_dir: Path, body: dict) -> dict:
    body = body or {}
    kind = str(body.get("op") or "")
    if kind == "add":
        return {"watch": add(data_dir, body.get("symbol"), body.get("cond"), body.get("value")),
                "watches": list_watches(data_dir)}
    if kind == "remove":
        return {"watches": remove(data_dir, str(body.get("id") or ""))}
    raise ValueError('op must be "add" or "remove"')


def _fmt(n: float) -> str:
    return f"{n:.2f}" if abs(n) < 10000 else f"{n:.4g}"


def _threshold_label(val: float) -> str:
    if float(val) == int(val):
        return str(int(val))
    return _fmt(val)


def evaluate(watch: dict, price: float, prev_close: float, day: str | None = None) -> tuple:
    """(fired, updated_watch, message_or_None). Price rules fire once then re-arm; pct once per day."""
    w = dict(watch)
    sym, cond, val = w["symbol"], w["cond"], float(w["value"])
    day = day or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if cond == "above":
        if w.get("armed", True) and price >= val:
            w["armed"] = False
            return True, w, f"{sym} is {_fmt(price)}, above your {_threshold_label(val)}"
        if not w.get("armed", True) and price < val:
            w["armed"] = True
        return False, w, None
    if cond == "below":
        if w.get("armed", True) and price <= val:
            w["armed"] = False
            return True, w, f"{sym} is {_fmt(price)}, below your {_threshold_label(val)}"
        if not w.get("armed", True) and price > val:
            w["armed"] = True
        return False, w, None
    if cond == "pct":
        if not prev_close or prev_close <= 0:
            return False, w, None
        move = abs(price - prev_close) / prev_close * 100
        if move >= val and w.get("fired_day") != day:
            w["fired_day"] = day
            return True, w, f"{sym} is {_fmt(price)}, moved {_fmt(move)}% (your {_threshold_label(val)}%)"
        return False, w, None
    return False, w, None


def _tls() -> ssl.SSLContext:
    """Verified TLS. The python.org build has no CA bundle of its own, so use certifi's when it is installed."""
    try:
        import certifi
    except ImportError:
        return ssl.create_default_context()
    return ssl.create_default_context(cafile=certifi.where())


def parse_chart(data: dict):
    """(price, previous_close) from a Yahoo chart reply that includes pre/post-market bars.

    regularMarketPrice only moves during the regular session, so pre- and after-hours moves
    (like SOXS crossing 56 at 8:50 ET) never fired. Use the newest bar instead."""
    res = data["chart"]["result"][0]
    meta = res["meta"]
    price = float(meta["regularMarketPrice"])
    prev = meta.get("chartPreviousClose", meta.get("previousClose"))
    prev = float(prev) if prev is not None else 0.0
    closes = (res.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
    stamps = res.get("timestamp") or []
    for ts, c in zip(reversed(stamps), reversed(closes)):
        if c is None:
            continue
        price = float(c)
        start = (meta.get("currentTradingPeriod", {}).get("regular") or {}).get("start")
        if start and ts < start and meta.get("regularMarketPrice"):
            prev = float(meta["regularMarketPrice"])  # pre-market: yesterday's close is the regular price
        break
    return price, prev


def fetch_price(symbol: str):
    """(latest price incl. pre/post-market, previousClose) or raise. Only the symbol is sent out."""
    url = YAHOO + urllib.parse.quote(symbol, safe="") + "?interval=1m&range=1d&includePrePost=true"
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=8, context=_tls()) as resp:
        return parse_chart(json.loads(resp.read().decode()))


def post_alert(data_dir: Path, text: str):
    from mac_app import ctrl_backend as be
    board = be._load_module("vibi_message_board", Path(data_dir), "VIBI_MESSAGE_BOARD", "message_board.py")
    if board is None:
        return
    try:
        board.post_message(text, Path(data_dir), source="Ticker", channel="alerts")
    except (OSError, ValueError):
        pass


def tick(data_dir: Path, fetch=fetch_price, post=post_alert, day: str | None = None) -> list:
    """One poll pass. No network when there are no watches. Returns fired alert texts."""
    with _lock(data_dir):
        watches = _load(data_dir)
        if not watches:
            return []
    fired_msgs, updated = [], []
    for w in watches:
        try:
            price, prev = fetch(w["symbol"])
        except Exception as e:
            _log.warning("ticker %s: price fetch failed: %s", w["symbol"], e)
            updated.append(w)
            continue
        hit, nw, msg = evaluate(w, float(price), float(prev or 0), day=day)
        updated.append(nw)
        if hit and msg:
            try:
                post(Path(data_dir), msg)
                fired_msgs.append(msg)
            except Exception:
                pass
    with _lock(data_dir):
        # merge by id so concurrent adds/removes are not wiped
        current = {str(w.get("id")): w for w in _load(data_dir)}
        for w in updated:
            if str(w.get("id")) in current:
                current[str(w["id"])] = w
        _save(data_dir, list(current.values()))
    return fired_msgs


def _loop(data_dir: Path, interval: float):
    while not _stop.wait(interval):
        try:
            tick(data_dir)
        except Exception:
            pass
        try:
            from mac_app import ctrl_signals
            ctrl_signals.tick(data_dir)  # SOXL/SOXS crossover signal flips
        except Exception:
            _log.warning("signal flip check failed", exc_info=True)


def start_watcher(data_dir: Path, interval: float = POLL_S):
    """Daemon thread that polls every `interval` seconds. Idempotent."""
    global _thread
    if _thread and _thread.is_alive():
        return _thread
    _stop.clear()
    _thread = threading.Thread(target=_loop, args=(Path(data_dir), interval), daemon=True, name="ctrl-tickers")
    _thread.start()
    return _thread


def stop_watcher():
    _stop.set()
