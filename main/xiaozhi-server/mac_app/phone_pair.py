"""Hands the Vibi iPhone app a fresh pairing link as it starts, with no clipboard and no Safari page.

devicectl starts the app on the paired iPhone with VIBI_PAIR=vibi://pair?u=https://HOST&c=CODE in its environment
(passed as DEVICECTL_CHILD_VIBI_PAIR, so the one-time code is never on a command line). devicectl reaches the phone
over the cable or the encrypted CoreDevice link Xcode paired, never plain Wi-Fi. The app trades the code (2 minutes,
one use) for the key over the Cloudflare https link, as the pairing page does.
"""
import json
import os
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlencode, urlparse

BUNDLE = "com.voicebox.vibichart"
XCODE = Path.home() / "Downloads/Xcode.app/Contents/Developer"


def _env():
    env = dict(os.environ)
    if "DEVELOPER_DIR" not in env and XCODE.is_dir():
        env["DEVELOPER_DIR"] = str(XCODE)
    return env


def link(url, code):
    """The vibi://pair link for an https tunnel address."""
    return "vibi://pair?" + urlencode({"u": url.rstrip("/"), "c": code})


def phone(run=subprocess.run):
    """The UDID of the first iPhone Xcode has paired, or None."""
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "devices.json"
        r = run(["xcrun", "devicectl", "list", "devices", "--json-output", str(out)], env=_env(), capture_output=True, timeout=60)
        if r.returncode != 0 or not out.exists():
            return None
        for dev in json.loads(out.read_text()).get("result", {}).get("devices", []):
            if dev.get("hardwareProperties", {}).get("platform") == "iOS" and dev.get("connectionProperties", {}).get("pairingState") == "paired":
                return dev["hardwareProperties"].get("udid")
    return None


def send(url, new_code, run=subprocess.run):
    """Restarts the app on the iPhone with a fresh pairing link. None when it was sent, else what went wrong. Never
    raises: an iPhone that is away makes devicectl hang until its timeout, and that must not end the caller's loop."""
    try:
        return _send(url, new_code, run)
    except subprocess.TimeoutExpired:
        return "The iPhone did not answer in time (is it unlocked, on the same Wi-Fi?)"
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return f"Could not reach the iPhone ({type(exc).__name__})"


def _send(url, new_code, run):
    if not (url or "").startswith("https://"):
        return "The remote link is not running"
    udid = phone(run)
    if not udid:
        return "No paired iPhone found: plug it in or keep it on the same Wi-Fi, unlocked"
    env = _env()
    env["DEVICECTL_CHILD_VIBI_PAIR"] = link(url, new_code())
    r = run(["xcrun", "devicectl", "device", "process", "launch", "--device", udid, "--terminate-existing", BUNDLE],
            env=env, capture_output=True, timeout=90)
    if r.returncode != 0:
        return "The iPhone did not start the Vibi app (is it unlocked?)"
    return None


def behind(url, app_host):
    """True when the app last reached the Mac through some other address than the tunnel's (or was never seen)."""
    return bool(url) and urlparse(url).hostname != app_host


def follow(get_url, new_code, kept_at_start=False, every=15, retry=60, tries=10, slow=300, send=send, sleep=None, rounds=None,
           ask=None, app_host=None):
    """Re-pairs the iPhone app whenever the tunnel gets a new address (and at start, unless the old one was kept), so a
    restarted tunnel never leaves the app on a dead address. A failed send is tried again every `retry` seconds, `tries`
    times. After that the remote link's health check (every `slow` seconds) covers the app too: while `app_host()` (the
    address the app last reached the Mac through) is not the tunnel's, the phone was away or locked, so the link is sent
    again; without `app_host` a failed link is simply retried at that pace until it lands. `ask` is a file (data/pair_phone.cmd: touch it) that asks for a
    send now. Runs until `rounds` checks are done (None: for ever)."""
    import time
    sleep = sleep or time.sleep
    seen = get_url() if kept_at_start else None
    due, left, wait, n, check = None, 0, 0.0, 0, float(slow)
    while rounds is None or n < rounds:
        n += 1
        try:
            url = get_url()
        except Exception:
            url = None
        if url and url != seen:
            seen, due, left, wait = url, url, tries, 0.0
        elif app_host is not None and check <= 0:
            check = float(slow)
            try:
                away = behind(url, app_host())
            except Exception:
                away = False
            if not due and away:
                due, left, wait = url, 1, 0.0
        if ask is not None and ask.exists():
            ask.unlink(missing_ok=True)
            if url:
                due, left, wait = url, 1, 0.0
        if due and wait <= 0:
            try:
                problem = send(due, new_code)
            except Exception as exc:  # this thread is the only one that re-pairs the phone: it must never die
                problem = f"Could not send the link ({type(exc).__name__})"
            left -= 1
            print(f"[pair-phone] {'sent the new link to the iPhone app' if problem is None else problem}", flush=True)
            if ask is not None:  # Vibi's own output goes nowhere: leave the last result next to the ask file
                try:
                    ask.with_suffix(".json").write_text(json.dumps({"at": time.time(), "ok": problem is None, "problem": problem}))
                except OSError:
                    pass
            if problem is None or (left <= 0 and app_host is not None):
                due = None
            wait = retry if left > 0 else slow
        sleep(every)
        wait -= every
        check -= every
