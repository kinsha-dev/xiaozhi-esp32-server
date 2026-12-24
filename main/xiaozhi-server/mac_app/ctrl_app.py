"""The Vibi app (voice-note-box/chart-overlay): its key into Vibi Ctrl, how an iPhone is paired, and how it finds the
remote address again at home. Nothing readable ever crosses the Wi-Fi.

- data/vibi_app_key (mode 600): a long random key. Ctrl's remote listener accepts it in the X-Vibi-App header.
  "Unpair Vibi app" deletes it; every paired app is then shut out.
- data/vibi_app.json (mode 600): the port of Ctrl's remote listener (127.0.0.1 only), for the Mac's Reader overlay.
- Pairing goes through the Cloudflare link (https) and needs a passkey sign-in: Vibi Ctrl's /app-pair page (passkey
  session only) makes a one-time code (2 minutes) and opens vibi://pair?u=ADDRESS&c=CODE in the app on the same
  phone; the app trades the code for the key at POST /api/app-pair, over https.
- PairServer, on the Wi-Fi (port 8769), answers only the local network and one question:
    GET /vibi-app/where?n=NONCE -> {"box"}: the current Cloudflare address encrypted (AES-256-CBC) and signed
    (HMAC-SHA256, over the nonce too) with keys made from the app key, so only a paired app can read or trust it.
"""
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

PAIR_PORT = 8769
PAIR_SECONDS = 120
PAIR_TRIES = 5
KEY_FILE = "vibi_app_key"
INFO_FILE = "vibi_app.json"
SEEN_FILE = "vibi_app_seen.json"  # the public address the paired app last reached the Mac through
NONCE = re.compile(r"^[A-Za-z0-9]{16,64}$")


def _write_private(path: Path, text: str):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(text)
    os.chmod(path, 0o600)


def key(data_dir, create=False):
    """The app key, or "" when no app is paired (and `create` is False)."""
    f = Path(data_dir) / KEY_FILE
    try:
        k = f.read_text().strip()
        if len(k) >= 32:
            return k
    except OSError:
        pass
    if not create:
        return ""
    k = secrets.token_urlsafe(32)
    _write_private(f, k)
    return k


def revoke(data_dir):
    try:
        (Path(data_dir) / KEY_FILE).unlink()
    except FileNotFoundError:
        pass


def key_ok(data_dir, got) -> bool:
    k = key(data_dir)
    return bool(k) and bool(got) and hmac.compare_digest(str(got).encode(), k.encode())


_seen = {}


def seen(data_dir, host):
    """The paired app just reached the Mac through `host` (its https tunnel address): noted for the health check."""
    host = (host or "").split(":")[0].lower()
    if not host or _seen.get(str(data_dir)) == host:
        return
    try:
        _write_private(Path(data_dir) / SEEN_FILE, json.dumps({"host": host, "at": time.time()}))
        _seen[str(data_dir)] = host
    except OSError:
        pass


def last_host(data_dir):
    """The address the app last used, or None when it was never seen."""
    try:
        return json.loads((Path(data_dir) / SEEN_FILE).read_text()).get("host") or None
    except (OSError, ValueError):
        return None


def publish_port(data_dir, port):
    key(data_dir, create=True)  # the Mac's own Reader overlay uses it from the start
    try:
        _write_private(Path(data_dir) / INFO_FILE, json.dumps({"port": port}))
    except OSError:
        pass


def local_network(addr) -> bool:
    """True for a phone on the same network: private, link-local or loopback addresses only."""
    try:
        ip = ipaddress.ip_address(str(addr).split("%")[0])
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return ip.is_private or ip.is_link_local or ip.is_loopback


def wifi_address():
    """The Mac's own address on the home network (no packet is sent), or ""."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.168.0.1", 9))
        return s.getsockname()[0]
    except OSError:
        return ""
    finally:
        s.close()


def rotate(data_dir):
    """Unpair every app: a new key, so the Mac's own Reader overlay keeps working."""
    revoke(data_dir)
    return key(data_dir, create=True)


def tunnel_url(data_dir):
    """The remote address Ctrl's tunnel published (data/ctrl_tunnel.json), or "" when it is off."""
    try:
        d = json.loads((Path(data_dir) / "ctrl_tunnel.json").read_text())
        return str(d.get("url") or "") if d.get("running") else ""
    except (OSError, ValueError, AttributeError):
        return ""


def _subkeys(k):
    return (hmac.new(k.encode(), b"vibi-enc", hashlib.sha256).digest(), hmac.new(k.encode(), b"vibi-mac", hashlib.sha256).digest())


def seal(k, nonce, text):
    """base64(iv | ciphertext | tag): AES-256-CBC with PKCS7, then HMAC-SHA256 over nonce | iv | ciphertext."""
    import base64
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    enc, mac = _subkeys(k)
    iv = os.urandom(16)
    pad = padding.PKCS7(128).padder()
    data = pad.update(text.encode()) + pad.finalize()
    e = Cipher(algorithms.AES(enc), modes.CBC(iv)).encryptor()
    ct = e.update(data) + e.finalize()
    tag = hmac.new(mac, nonce.encode() + iv + ct, hashlib.sha256).digest()
    return base64.b64encode(iv + ct + tag).decode()


def unseal(k, nonce, box):
    """The text, or None when the box was not made with this key for this nonce (the app does the same)."""
    import base64
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    enc, mac = _subkeys(k)
    raw = base64.b64decode(box)
    iv, ct, tag = raw[:16], raw[16:-32], raw[-32:]
    if len(raw) < 64 or not hmac.compare_digest(tag, hmac.new(mac, nonce.encode() + iv + ct, hashlib.sha256).digest()):
        return None
    d = Cipher(algorithms.AES(enc), modes.CBC(iv)).decryptor()
    un = padding.PKCS7(128).unpadder()
    return (un.update(d.update(ct) + d.finalize()) + un.finalize()).decode()


class Pairing:
    """One-time pairing codes (made only behind a passkey sign-in) and the Wi-Fi answer.
    `url()` gives the current Cloudflare address ("" when it is off)."""

    def __init__(self, data_dir, url=lambda: "", clock=time.monotonic):
        self.data_dir, self.url, self.clock = Path(data_dir), url, clock
        self._lock = threading.Lock()
        self.code, self.until, self.tries = "", 0.0, 0

    def new_code(self):
        with self._lock:
            self.code = secrets.token_urlsafe(24)
            self.until, self.tries = self.clock() + PAIR_SECONDS, 0
            return self.code

    def redeem(self, code):
        """(status, answer): the key for a valid code, which is then used up."""
        with self._lock:
            live = bool(self.code) and self.clock() < self.until
            ok = live and hmac.compare_digest(str(code or "").encode(), self.code.encode())
            if not ok:
                self.tries += 1
                if self.tries >= PAIR_TRIES:
                    self.code = ""
                return 403, {"error": "This pairing link is used up or expired. Open Pair Vibi app again."}
            self.code = ""
        ip = wifi_address()  # told over https, so the app can ask the Mac for a new address when at home
        return 200, {"key": key(self.data_dir, create=True), "wifi": f"{ip}:{PAIR_PORT}" if ip else ""}

    def where(self, nonce):
        k = key(self.data_dir)
        if not k:
            return 404, {"error": "not paired"}
        if not NONCE.match(str(nonce or "")):
            return 400, {"error": "bad nonce"}
        return 200, {"box": seal(k, nonce, self.url() or "")}

    def handle(self, method, path, query, client, body=b""):
        if not local_network(client):
            return 403, {"error": "only on the same network"}
        if path == "/vibi-app/where" and method == "GET":
            return self.where(query.get("n"))
        return 404, {"error": "not found"}


class PairServer:
    def __init__(self, pairing, port=PAIR_PORT, host="0.0.0.0"):
        self.pairing, self.port, self.host, self.httpd = pairing, port, host, None

    def start(self):
        pairing = self.pairing

        class H(BaseHTTPRequestHandler):
            def _go(self, method):
                u = urlparse(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                n = min(int(self.headers.get("Content-Length") or 0), 513)
                body = self.rfile.read(n) if method == "POST" else b""
                code, obj = pairing.handle(method, u.path, q, self.client_address[0], body)
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self._go("GET")

            def do_POST(self):
                self._go("POST")

            def log_message(self, *a):
                pass

        try:
            self.httpd = ThreadingHTTPServer((self.host, self.port), H)
        except OSError:
            return False
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return True

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None
