"""Start/stop remote access to Vibi Ctrl's login-protected remote listener: a Cloudflare quick tunnel. A Tailscale
Funnel (a fixed https address) is used only on demand: write "funnel" to data/ctrl_tunnel.cmd (bin/vibi-tunnel funnel);
"start" goes back to Cloudflare. Tailscale is never started or used on its own. The app starts it on launch
(VIBI_TUNNEL_ON_START=0 turns that off). cloudflared runs on its own, so an app restart takes over the running tunnel and
keeps its address; only stop() ends it. The app polls data/ctrl_tunnel.cmd ("start"/"stop", written by bin/vibi-tunnel)
and publishes data/ctrl_tunnel.json."""
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path

URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
TS_URL_RE = re.compile(r"https://[a-z0-9.-]+\.ts\.net")
DROPPED = "Tunnel not found"  # cloudflared's error once Cloudflare has forgotten a quick tunnel: it never comes back
REGISTERED = "Registered tunnel connection"
CHECK_EVERY = 30  # seconds between looks at the log for a dropped tunnel
HEALTH_EVERY = 300  # seconds between requests to the public address (the first one waits as long: new DNS is slow)
HEALTH_MISSES = 2  # failed health checks in a row before the tunnel is replaced


def dropped(log: str, times: int = 3) -> bool:
    """True when the quick tunnel is gone for good: cloudflared keeps retrying, but every try since its last good
    connection ended in "Tunnel not found" (at least `times` of them). Its address no longer exists anywhere."""
    tail = log.rsplit(REGISTERED, 1)[-1]
    return tail.count(DROPPED) >= times


def healthy(url: str, timeout: float = 15) -> bool:
    """Whether the public address answers with Vibi Ctrl's own reply (the sign-in page, a redirect, a refusal). The
    name is looked up through Cloudflare's DNS over https when this Mac's resolver can't: macOS keeps a "no such name"
    answer for minutes, which says nothing about the tunnel. Only GET /, which never counts as a failed sign-in."""
    import http.client
    import socket
    import ssl
    import urllib.request

    host = url.split("//", 1)[-1].split("/")[0]
    try:  # python.org's Python has no CA certificates of its own
        import certifi
        tls = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        tls = ssl.create_default_context()
    try:
        addr = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)[0][4][0]
    except OSError:
        try:
            req = urllib.request.Request(f"https://cloudflare-dns.com/dns-query?name={host}&type=A", headers={"accept": "application/dns-json"})
            answers = json.loads(urllib.request.urlopen(req, timeout=timeout, context=tls).read()).get("Answer") or []
            addr = next(a["data"] for a in answers if a.get("type") == 1)
        except (OSError, ValueError, StopIteration, KeyError):
            return False
    try:
        raw = socket.create_connection((addr, 443), timeout=timeout)
        conn = http.client.HTTPSConnection(host, timeout=timeout)
        conn.sock = tls.wrap_socket(raw, server_hostname=host)
        conn.request("GET", "/", headers={"User-Agent": "vibi-health"})
        status = conn.getresponse().status
        conn.close()
    except OSError:
        return False
    return status < 500  # Cloudflare answers 530 / 502 when the tunnel behind the name is gone


TS_PATHS = ("/Applications/Tailscale.app/Contents/MacOS/Tailscale", "/opt/homebrew/bin/tailscale", "/usr/local/bin/tailscale")


def tailscale_binary():
    return shutil.which("tailscale") or next((p for p in TS_PATHS if Path(p).exists()), None)


def funnel_url(port, exe=None, run=subprocess.run):
    """Serve `port` through Tailscale Funnel; the fixed https address, or None when Tailscale is missing, signed out,
    or Funnel/HTTPS is not enabled on the tailnet (the command then waits for the user, so it is given 12 s)."""
    exe = exe or tailscale_binary()
    if not exe:
        return None
    try:
        r = run([exe, "funnel", "--bg", str(port)], capture_output=True, text=True, timeout=12)
    except (OSError, subprocess.SubprocessError):
        return None
    found = TS_URL_RE.search(r.stdout or "") if r.returncode == 0 else None
    return found.group(0) if found else None


def funnel_off(exe=None, run=subprocess.run):
    """Stop serving anything through Tailscale Funnel, so an old address never points at a port another program reuses."""
    exe = exe or tailscale_binary()
    if exe:
        try:
            run([exe, "funnel", "--https=443", "off"], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass


class _Funnel:
    """The Tailscale Funnel serving the panel, with the parts of Popen that Tunnel uses. It outlives the app."""
    pid = 0

    def __init__(self, port, exe, run=subprocess.run):
        self.port, self.exe, self.run, self._at, self._up = port, exe, run, 0.0, True

    def poll(self):
        if time.monotonic() - self._at > 5:  # the watcher asks twice a second; look at Tailscale every 5 s
            self._at = time.monotonic()
            try:
                out = self.run([self.exe, "funnel", "status"], capture_output=True, text=True, timeout=5).stdout
                self._up = f"127.0.0.1:{self.port}" in out
            except (OSError, subprocess.SubprocessError):
                pass
        return None if self._up else 0

    def terminate(self):
        try:
            self.run([self.exe, "funnel", "--https=443", "off"], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass
        self._up = False

    kill = terminate

    def wait(self, timeout):
        pass


def _command_of(pid) -> str:
    try:
        return subprocess.run(["/bin/ps", "-ww", "-o", "command=", "-p", str(int(pid))], capture_output=True, text=True,
                              timeout=5).stdout.strip()
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""


def _is_tunnel(pid, port) -> bool:
    """True when process `pid` is a cloudflared serving this panel's `port` (a process id can be reused)."""
    words = _command_of(pid).split()
    return bool(words) and words[0].endswith("cloudflared") and f"http://127.0.0.1:{port}" in words


class _Kept:
    """A cloudflared started by an earlier run of the app, with the parts of Popen that Tunnel uses."""

    def __init__(self, pid, port):
        self.pid, self.port = pid, port

    def poll(self):
        try:
            os.kill(self.pid, 0)
            return None
        except OSError:
            return 0

    def _signal(self, sig):
        if _is_tunnel(self.pid, self.port):
            try:
                os.kill(self.pid, sig)
            except OSError:
                pass

    def terminate(self):
        self._signal(signal.SIGTERM)

    def kill(self):
        self._signal(signal.SIGKILL)

    def wait(self, timeout):
        end = time.monotonic() + timeout
        while self.poll() is None and _is_tunnel(self.pid, self.port):
            if time.monotonic() > end:
                raise subprocess.TimeoutExpired("cloudflared", timeout)
            time.sleep(0.1)


class Tunnel:
    def __init__(self, panel, data_dir):
        self.panel, self.data_dir = panel, Path(data_dir)
        self.proc, self.url, self.error = None, None, None
        self.kept = False  # True when the running tunnel was taken over from an earlier run
        self.health = None  # the last health check: {"ok", "at", "misses"}
        self._probe = healthy
        self._lock = threading.Lock()
        self._state = self.data_dir / "ctrl_tunnel_proc.json"  # pid, port and address of the running cloudflared
        self._log = self.data_dir / "logs" / "cloudflared.log"  # a file, not a pipe: it must outlive the app

    def binary(self):
        return shutil.which("cloudflared") or next((p for p in ("/opt/homebrew/bin/cloudflared", "/usr/local/bin/cloudflared") if Path(p).exists()), None)

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def link(self):
        """Link to copy: with the one-time login token while token login is on for this host (shown to the user only,
        never logged); the plain URL once a passkey replaces it."""
        if not self.url:
            return None
        host = self.url.split("//", 1)[-1]
        return f"{self.url}/?t={self.panel.remote_token()}" if self.panel.passkeys.token_login_enabled(host) else self.url

    def pair_link(self):
        """The remote link with /app-pair: opening it signs in (the one-time token while token login is on for this host)
        and shows the page that pairs the Vibi iPhone app. Shown to the user only, never logged."""
        link = self.link()
        if not link:
            return None
        base, _, token = link.partition("/?t=")
        return f"{base.rstrip('/')}/app-pair" + (f"?t={token}" if token else "")

    def named(self):
        """(tunnel name, hostname) of a configured named tunnel, else None."""
        try:
            d = json.loads((self.data_dir / "ctrl_tunnel_named.json").read_text())
            return (str(d["name"]), str(d["hostname"]).lower())
        except (OSError, ValueError, KeyError):
            return None

    def start(self):
        with self._lock:
            if self.running():
                return True
            exe = self.binary()
            if not exe:
                self.error = "cloudflared is not installed (brew install cloudflared)"
                self._publish()
                return False
            self.error, self.url, self.kept = None, None, False
            if self._take_over():
                return True
            port = self.panel.start_remote()
            funnel_off()  # no stale Funnel address left open while Cloudflare is in use
            named = self.named()  # stable hostname: passkeys survive restarts
            cmd = ([exe, "tunnel", "--no-autoupdate", "run", "--url", f"http://127.0.0.1:{port}", named[0]] if named
                   else [exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"])
            self._log.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self._log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=fd, start_new_session=True)
            finally:
                os.close(fd)
            if named:
                self.url = f"https://{named[1]}"
            self._save(port)
            threading.Thread(target=self._watch, args=(self.proc, port), daemon=True).start()
            self._publish()
            return True

    def _take_over(self) -> bool:
        """Reuse the tunnel an earlier run left running, on the same local port, so its address stays."""
        try:
            d = json.loads(self._state.read_text())
            pid, port, url = int(d["pid"]), int(d["port"]), d["url"]
        except (OSError, ValueError, KeyError, TypeError):
            return False
        if not _is_tunnel(pid, port):
            return False
        proc = _Kept(pid, port)
        try:
            if not url:
                raise OSError("no address yet")
            self.panel.start_remote(port)
        except OSError:  # unusable: end it, and start a fresh one
            proc.terminate()
            return False
        self.proc, self.url, self.kept = proc, url, True
        threading.Thread(target=self._watch, args=(proc, port), daemon=True).start()
        self._publish()
        return True

    def _save(self, port):
        try:
            self._state.write_text(json.dumps({"pid": self.proc.pid, "port": port, "url": self.url}))
        except OSError:
            pass

    def _use_funnel(self, port, replacing=None):
        """Serve the panel through Tailscale Funnel instead; False (nothing changed) when Funnel is not available."""
        ts = funnel_url(port)
        if not ts:
            return False
        if replacing is not None:
            replacing.terminate()
        self.proc, self.url, self.kept = _Funnel(port, tailscale_binary()), ts, False
        self._save(port)
        threading.Thread(target=self._watch, args=(self.proc, port), daemon=True).start()
        self._publish()
        return True

    def funnel(self):
        """On demand: move remote access from the Cloudflare tunnel to the Tailscale Funnel."""
        with self._lock:
            old = self.proc if self.running() else None
            port = self.panel.start_remote()
            if isinstance(old, _Funnel) or self._use_funnel(port, replacing=old):
                self.error = None
                self._publish()
                return True
            self.error = "Tailscale Funnel is not available (open Tailscale, sign in and enable Funnel)"
            self._publish()
            return False

    def _watch(self, proc, port):
        """Learn the address from cloudflared's log, and publish when the process ends. A quick tunnel Cloudflare has
        dropped (after a network outage, say) is replaced by a fresh one: its address would never work again."""
        quick = not isinstance(proc, _Funnel) and not self.named()
        last_check = last_health = time.monotonic()
        misses = 0
        while proc.poll() is None:
            # every 5 minutes: does the public address still reach this Mac? Two misses in a row replace a quick tunnel
            if self.proc is proc and self.url and time.monotonic() - last_health >= HEALTH_EVERY:
                last_health = time.monotonic()
                ok = self._probe(self.url)
                misses = 0 if ok else misses + 1
                self.health = {"ok": ok, "at": time.time(), "misses": misses}
                self._publish()
                if not ok:
                    print(f"[ctrl] remote link health check failed ({misses} of {HEALTH_MISSES})", flush=True)
                if quick and misses >= HEALTH_MISSES:
                    threading.Thread(target=self._replace_dropped, args=(proc,), daemon=True).start()
                    return
            if quick and self.proc is proc and time.monotonic() - last_check >= CHECK_EVERY:
                last_check = time.monotonic()
                try:
                    gone = dropped(self._log.read_text(errors="replace"))
                except OSError:
                    gone = False
                if gone:
                    threading.Thread(target=self._replace_dropped, args=(proc,), daemon=True).start()
                    return
            if self.proc is proc and not self.url:
                try:
                    found = URL_RE.search(self._log.read_text(errors="replace"))
                except OSError:
                    found = None
                if found:
                    self.url = found.group(0)
                    self._save(port)
                    self._publish()
            time.sleep(0.5)
        self._publish()

    def _replace_dropped(self, proc):
        """End a dropped quick tunnel and start a new one (a new address; the remote listener stays on its port)."""
        with self._lock:
            if self.proc is not proc:
                return
            proc.terminate()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
            self.proc, self.url, self.kept = None, None, False
            self._state.unlink(missing_ok=True)
        print("[ctrl] Cloudflare dropped the remote link: starting a new one (new address)", flush=True)
        if not self.start():
            print(f"[ctrl] remote access did not restart: {self.error}", flush=True)

    def stop(self):
        with self._lock:
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(5)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
            self.proc, self.url, self.kept = None, None, False
            self._state.unlink(missing_ok=True)
            self.panel.stop_remote()
            self._publish()

    def _publish(self):
        """Public state only: the token is never written here."""
        try:
            (self.data_dir / "ctrl_tunnel.json").write_text(json.dumps({"running": self.running(), "url": self.url, "error": self.error, "health": self.health}))
        except OSError:
            pass

    def poll_cmd(self):
        f = self.data_dir / "ctrl_tunnel.cmd"
        try:
            cmd = f.read_text().strip()
            f.unlink()
        except OSError:
            return
        if cmd == "start":
            self.start()
        elif cmd == "funnel":
            self.funnel()
        elif cmd == "stop":
            self.stop()

def start_on_launch(tunnel, copy, env=os.environ, tries=60):
    """Start (or take over) the tunnel when the app starts. A new address that still needs the login link gets that link
    copied to the clipboard. Returns the thread doing so, or None. VIBI_TUNNEL_ON_START=0 turns the whole thing off."""
    if env.get("VIBI_TUNNEL_ON_START", "1") == "0":
        return None
    if not tunnel.start():
        print(f"[ctrl] remote access did not start: {tunnel.error}", flush=True)
        return None
    if tunnel.kept:
        print(f"[ctrl] remote access kept: {tunnel.url}", flush=True)
        return None

    def announce():
        for _ in range(tries):
            if tunnel.url:
                link = tunnel.link()
                if link != tunnel.url:  # no passkey for this address yet
                    copy(link)  # may hold the login token: clipboard only, never logged
                print(f"[ctrl] remote access on: {tunnel.url}", flush=True)
                return
            time.sleep(0.5)

    thread = threading.Thread(target=announce, daemon=True)
    thread.start()
    return thread
