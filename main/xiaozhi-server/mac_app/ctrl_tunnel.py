"""Start/stop remote access to Vibi Ctrl's login-protected remote listener: a Cloudflare quick tunnel first; a Tailscale
Funnel (a fixed https address) is the backup, used when cloudflared is missing, gives no address within 25 s, exits, or
reports "Tunnel not found" (an expired tunnel). The app starts it on launch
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
                if self._use_funnel(self.panel.start_remote()):
                    return True
                self.error = "cloudflared is not installed (brew install cloudflared)"
                self._publish()
                return False
            self.error, self.url, self.kept = None, None, False
            if self._take_over():
                return True
            port = self.panel.start_remote()
            funnel_off()  # Cloudflare is primary: no stale Funnel address left open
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

    def _backup(self, proc, port):
        with self._lock:
            return self.proc is proc and self._use_funnel(port, replacing=proc)

    def _watch(self, proc, port):
        """Learn the address from cloudflared's log, and publish when the process ends. Moves to the Tailscale Funnel
        when cloudflared gives no address in 25 s, reports an expired tunnel, or exits on its own."""
        t0, checked, tried = time.monotonic(), 0.0, isinstance(proc, _Funnel)
        while proc.poll() is None:
            now = time.monotonic()
            if self.proc is proc and not self.url:
                try:
                    found = URL_RE.search(self._log.read_text(errors="replace"))
                except OSError:
                    found = None
                if found:
                    self.url = found.group(0)
                    self._save(port)
                    self._publish()
                elif not tried and now - t0 > 25:
                    tried = True
                    if self._backup(proc, port):
                        return
            elif self.proc is proc and self.url and not tried and now - checked > 10:
                checked = now
                try:
                    dead = "Tunnel not found" in self._log.read_text(errors="replace")[-3000:]
                except OSError:
                    dead = False
                if dead:
                    tried = True
                    if self._backup(proc, port):
                        return
            time.sleep(0.5)
        if self.proc is proc and not tried:  # cloudflared ended by itself (stop() clears self.proc first)
            self._backup(proc, port)
        self._publish()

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
            (self.data_dir / "ctrl_tunnel.json").write_text(json.dumps({"running": self.running(), "url": self.url, "error": self.error}))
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
