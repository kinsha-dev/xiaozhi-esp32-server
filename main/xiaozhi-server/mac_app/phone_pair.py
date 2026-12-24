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
from urllib.parse import urlencode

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
    """Restarts the app on the iPhone with a fresh pairing link. None when it was sent, else what went wrong."""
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


def follow(get_url, new_code, kept_at_start=False, every=15, retry=60, tries=10, slow=300, send=send, sleep=None, rounds=None,
           ask=None):
    """Re-pairs the iPhone app whenever the tunnel gets a new address (and at start, unless the old one was kept), so a
    restarted tunnel never leaves the app on a dead address. A failed send is tried again every `retry` seconds, `tries`
    times; after that (the phone is away or locked) every `slow` seconds, the remote link's health check pace, until it
    lands or the address changes again. `ask` is a file (data/pair_phone.cmd: touch it) that asks for a
    send now. Runs until `rounds` checks are done (None: for ever)."""
    import time
    sleep = sleep or time.sleep
    seen = get_url() if kept_at_start else None
    due, left, wait, n = None, 0, 0.0, 0
    while rounds is None or n < rounds:
        n += 1
        url = get_url()
        if url and url != seen:
            seen, due, left, wait = url, url, tries, 0.0
        if ask is not None and ask.exists():
            ask.unlink(missing_ok=True)
            if url:
                due, left, wait = url, 1, 0.0
        if due and wait <= 0:
            problem = send(due, new_code)
            left -= 1
            print(f"[pair-phone] {'sent the new link to the iPhone app' if problem is None else problem}", flush=True)
            if ask is not None:  # Vibi's own output goes nowhere: leave the last result next to the ask file
                try:
                    ask.with_suffix(".json").write_text(json.dumps({"at": time.time(), "ok": problem is None, "problem": problem}))
                except OSError:
                    pass
            if problem is None:
                due = None
            wait = retry if left > 0 else slow
        sleep(every)
        wait -= every
