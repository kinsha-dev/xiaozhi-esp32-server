"""Vibi Ctrl: control panel opened by Ctrl+I (global hotkey) or the menu item. A tiny local web server (127.0.0.1,
random port, per-run token) serves ctrl_ui/index.html and a JSON API; the panel opens in the default browser."""
import ctypes
import ctypes.util
import hmac
import json
import os
import re
import secrets
import subprocess
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

from mac_app import ctrl_app
from mac_app import ctrl_backend as be
from mac_app import ctrl_items
from mac_app import ctrl_search
from mac_app import ctrl_tickers
from mac_app import ctrl_whatsapp
from mac_app.ctrl_passkey import JS, LOGIN_HTML, Passkeys

UI = Path(__file__).with_name("ctrl_ui") / "index.html"
APP_PAIR_HTML = (b"<!doctype html><meta name=viewport content='width=device-width,initial-scale=1'><title>Pair Vibi app</title>"
                 b"<style>body{font:17px -apple-system,sans-serif;margin:2rem;background:#111;color:#eee}a{color:#7cf}"
                 b"a.go{display:inline-block;padding:.8rem 1.4rem;background:#2a6;color:#fff;border-radius:12px;text-decoration:none}</style>"
                 b"<h2>Pair Vibi app</h2>__BODY__")
VIBI_APP = Path.home() / "Applications/Vibi.app"
KEY_I, MOD_CTRL = 34, 0x1000  # kVK_ANSI_I, controlKey
ALT_MODS = 0x1000 | 0x800  # Ctrl+Option, a fallback when Ctrl+I is taken or unreliable


def page() -> bytes:
    """The panel's HTML with every ctrl_ui/plugins/*.js inlined, so a feature is added or removed as one file."""
    scripts = b"".join(b"<script>\n" + f.read_bytes() + b"</script>\n" for f in sorted((UI.parent / "plugins").glob("*.js")))
    return UI.read_bytes().replace(b"<!--PLUGINS-->", scripts)


def byte_range(data, header):
    """(status, bytes, Content-Range) for one HTTP Range header. Video players need this to start and seek."""
    found = re.match(r"^bytes=(\d*)-(\d*)$", str(header or "").strip())
    if not found or found.group(1) == found.group(2) == "":
        return 200, data, ""
    size, first, last = len(data), found.group(1), found.group(2)
    start = int(first) if first else max(size - int(last), 0)
    end = min(int(last), size - 1) if first and last else size - 1
    if start >= size or start > end:
        return 416, b"", f"bytes */{size}"
    return 206, data[start:end + 1], f"bytes {start}-{end}/{size}"


def _media_range(path, headers, code, data):
    """Status, body and extra headers for a response; only /media/ answers byte ranges."""
    if code != 200 or not path.startswith("/media/"):
        return code, data, {}
    code, data, content_range = byte_range(data, headers.get("Range"))
    return code, data, {"Accept-Ranges": "bytes", **({"Content-Range": content_range} if content_range else {})}


class CtrlPanel:
    def __init__(self, data_dir, server_dir, rerun, quit_app=lambda: None, set_muted=None, set_stealth=None):
        """rerun(text) -> bool: replays `text` as a fresh voice turn (so the usual spoken confirmation applies)."""
        self.data_dir, self.server_dir, self._rerun, self._quit = Path(data_dir), Path(server_dir), rerun, quit_app
        self._set_muted = set_muted
        self._set_stealth = set_stealth
        self.token = secrets.token_urlsafe(16)
        self.httpd = None
        self.port = None
        self.tunnel_httpd = None
        self.tunnel_port = None
        self.passkeys = Passkeys(self.data_dir)
        self.pairing = ctrl_app.Pairing(self.data_dir, url=lambda: ctrl_app.tunnel_url(self.data_dir))

    def handle(self, method, path, query, body=None):
        """Returns (status, content-type, bytes)."""
        if path == "/":
            if query.get("t") != self.token:
                return 403, "text/plain", b"forbidden"
            return 200, "text/html", page().replace(b"__TOKEN__", self.token.encode())
        if query.get("t") != self.token:
            return 403, "application/json", b'{"error":"forbidden"}'
        if path == "/reader" or path.startswith("/reader/"):
            return be.reader(self.data_dir, method, path[len("/reader"):] or "/", query, body, self.token)
        if path == "/board/api/messages" and method == "GET":
            return 200, "application/json", json.dumps(be.board(self.data_dir, query)).encode()
        if path.startswith("/media/") and method == "GET":
            found = be.media(self.data_dir, path[len("/media/"):])
            return (200, found[1], found[0]) if found else (404, "application/json", b'{"error":"no such file"}')
        try:
            if path == "/api/transcribe" and method == "POST":
                try:
                    return 200, "application/json", json.dumps(be.transcribe(str(body.get("audio", "")))).encode()
                except ValueError as e:
                    return 400, "application/json", json.dumps({"error": str(e)}).encode()
            if path == "/api/chat" and method == "POST" and body.get("to") == "note":
                try:
                    if body.get("file"):
                        raise ValueError("files can't be added to a note")
                    ctrl_items.add_note(self.data_dir, str(body.get("text", "")))
                except ValueError as e:
                    return 400, "application/json", json.dumps({"error": str(e)}).encode()
                return 200, "application/json", b'{"id": "", "to": "note", "note": "Note saved"}'
            if path == "/api/chat" and method == "POST":
                try:
                    todo = be.todo_chat(self.data_dir, str(body.get("to", "")), str(body.get("text", "")), body.get("file"))
                except ValueError as e:
                    return 400, "application/json", json.dumps({"error": str(e)}).encode()
                if todo:
                    return 200, "application/json", json.dumps(todo).encode()
            if path == "/api/whatsapp" and method == "POST":
                try:
                    contact = str(body.get("contact", ""))
                    if body.get("confirmed") is True:
                        out = ctrl_whatsapp.send(self.data_dir, contact, str(body.get("text", "")), str(body.get("phone", "")))
                    else:  # who would get it, for the user to confirm
                        out = ctrl_whatsapp.resolve(self.data_dir, contact)
                except ValueError as e:
                    return 400, "application/json", json.dumps({"error": str(e)}).encode()
                return 200, "application/json", json.dumps(out).encode()
            if path in ("/api/search", "/api/edit"):
                try:
                    if path == "/api/search" and method == "GET":
                        data = ctrl_search.search(self.data_dir, query.get("q", ""), query.get("scope", "all"), remote=bool(query.get("remote")))
                    elif path == "/api/edit" and method == "POST":
                        data = {"item": ctrl_search.edit(self.data_dir, *(str(body.get(k, "")) for k in ("kind", "id", "text", "old")))}
                    else:
                        return 404, "application/json", b'{"error":"not found"}'
                except KeyError:
                    return 404, "application/json", b'{"error":"it is gone: search again"}'
                except ValueError as e:
                    return 400, "application/json", json.dumps({"error": str(e)}).encode()
            elif path == "/api/todos":
                try:
                    if method == "POST":
                        data = {"todo": be.todo_op(self.data_dir, str(body.get("op", "")), str(body.get("text", "")),
                                                   str(body.get("id", "")))}
                    else:
                        data = {"todos": be.todos(self.data_dir)}
                except KeyError:
                    return 404, "application/json", b'{"error":"no such todo"}'
                except ValueError as e:
                    return 400, "application/json", json.dumps({"error": str(e)}).encode()
            elif path == "/api/history" and method == "GET":
                data = be.history(self.data_dir, query.get("kind", "actions"))
            elif path == "/api/messages" and method == "GET":
                try:
                    hours = float(query.get("hours", 48))
                except ValueError:
                    hours = 48
                try:  # the chat asks for its newest 25, 50, 75... as you scroll up
                    limit = min(max(int(query.get("limit", 300)), 1), 1000)
                except ValueError:
                    limit = 300
                data = be.messages(self.data_dir, limit=limit, hours=hours, type=query.get("type", "all"),
                                   direction=query.get("direction", "all"), input=query.get("input", "all"),
                                   action=query.get("action", "recognized"))
            elif path == "/api/stealth" and method == "GET":
                data = {"on": (self.data_dir / "stealth").exists()}
            elif path == "/api/stealth" and method == "POST":
                on = bool(body.get("on"))
                if self._set_stealth:
                    self._set_stealth(on)
                else:
                    (self.data_dir / "stealth").write_text("1") if on else (self.data_dir / "stealth").unlink(missing_ok=True)
                data = {"ok": True, "on": on}
            elif path == "/api/chat" and method == "POST" and str(body.get("to") or "") == "siri":
                try:
                    data = be.siri_chat(self.data_dir, str(body.get("text", "")), body.get("file"),
                                        confirmed=body.get("confirmed") is True)
                except ValueError as e:
                    return 400, "application/json", json.dumps({"error": str(e)}).encode()
            elif path == "/api/chat" and method == "POST" and body.get("to") == "vibi":
                text = " ".join(str(body.get("text", "")).split())
                if not text or len(text) > be.CHAT_LIMIT:
                    return 400, "application/json", b'{"error":"empty or too long"}'
                # "Draw this picture" and "send this to ..." use the newest file in data/uploads, so it must be there before the command runs.
                try:
                    be.save_uploads(self.data_dir, body.get("file"), body.get("files"))
                except ValueError as e:
                    return 400, "application/json", json.dumps({"error": str(e)}).encode()
                # A typed command to Vibi itself: runs like a spoken one, silently in Stealth (reply shows in Chat).
                if not self._rerun(text):
                    return 409, "application/json", b'{"error":"Could not start (busy or muted)"}'
                if not body.get("voice"):  # an unmarked command shows as spoken
                    be.note_typed(self.data_dir, "vibi", text)
                data = {"id": "", "to": "vibi"}
            elif path == "/api/chat" and method == "POST" and body.get("to") == "computer":
                text = " ".join(str(body.get("text", "")).split())
                if not text or len(text) > be.CHAT_LIMIT:
                    return 400, "application/json", b'{"error":"empty or too long"}'
                # Replayed as a voice request, so Vibi's usual spoken yes applies to anything that sends, buys, deletes or logs in.
                if not self._rerun(f"Use the computer to {text}"):
                    return 409, "application/json", b'{"error":"Could not start (busy or muted)"}'
                if not body.get("voice"):
                    be.note_typed(self.data_dir, "computer", text)
                data = {"id": "", "to": "computer", "note": "Vibi will ask you out loud before anything risky."}
            elif path == "/api/chat" and method == "POST":
                try:
                    f = body.get("file")
                    data = be.chat(self.data_dir, str(body.get("to", "")), str(body.get("text", "")),
                                   f if isinstance(f, dict) else None, bool(body.get("new_thread")),
                                   body.get("files") if isinstance(body.get("files"), list) else None,
                                   str(body.get("thread_id") or ""))
                except ValueError as e:
                    return 400, "application/json", json.dumps({"error": str(e)}).encode()
            elif path == "/api/components" and method == "GET":
                data = be.components(self.data_dir, self.server_dir)
            elif path == "/api/restart" and method == "POST":
                data = be.restart(str(body.get("key", "")), relaunch=self._relaunch)
            elif path == "/api/style" and method == "GET":
                data = {"style": be.get_style(self.data_dir), "styles": list(be.STYLES)}
            elif path == "/api/style" and method == "POST":
                data = {"style": be.set_style(self.data_dir, str(body.get("style", "")))}
            elif path == "/api/mute" and method == "POST" and self._set_muted:
                self._set_muted(bool(body.get("on")))
                data = {"ok": True, "muted": bool(body.get("on"))}
            elif path == "/api/rerun" and method == "POST":
                data = self.do_rerun(str(body.get("kind", "")), str(body.get("id", "")))
            elif path == "/api/tickers":
                try:
                    if method == "GET":
                        data = {"watches": ctrl_tickers.list_watches(self.data_dir)}
                    elif method == "POST":
                        data = ctrl_tickers.op(self.data_dir, body or {})
                    else:
                        return 404, "application/json", b'{"error":"not found"}'
                except ValueError as e:
                    return 400, "application/json", json.dumps({"error": str(e)}).encode()
            else:
                return 404, "application/json", b'{"error":"not found"}'
        except Exception as e:
            return 500, "application/json", json.dumps({"error": str(e)[:200]}).encode()
        return 200, "application/json", json.dumps(data).encode()

    def do_rerun(self, kind, id_):
        item = be.find_rerun(self.data_dir, kind, id_)
        if not item:
            return {"ok": False, "error": "nothing to replay for this entry"}
        ok = self._rerun(item["text"])
        if ok:
            be.note_typed(self.data_dir, "rerun", item["text"])
        note = ("Replayed as a voice request: Vibi will ask you to confirm out loud before doing it."
                if item["risky"] else "Replayed as a voice request.")
        return {"ok": bool(ok), "risky": item["risky"], "note": note if ok else "Could not start a session (busy or muted)."}

    def _relaunch(self):
        subprocess.Popen(["sh", "-c", f"sleep 2; open '{VIBI_APP}'"], start_new_session=True)
        self._quit()

    def start(self):
        panel = self

        class H(BaseHTTPRequestHandler):
            def _go(self, method):
                u = urlparse(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                body = None
                if method == "POST":
                    n = int(self.headers.get("Content-Length") or 0)
                    if u.path.startswith("/reader/"):
                        body = self.rfile.read(n)
                    else:
                        try:
                            body = json.loads(self.rfile.read(n) or b"{}")
                        except ValueError:
                            body = {}
                code, ctype, data = panel.handle(method, u.path, q, body)
                code, data, extra = _media_range(u.path, self.headers, code, data)
                self.send_response(code)
                self.send_header("Content-Type", ctype + "; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                for k, v in extra.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self._go("GET")

            def do_POST(self):
                self._go("POST")

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        ctrl_tickers.start_watcher(self.data_dir)

    # ---- remote access (Cloudflare quick tunnel) -------------------------------------------------------------
    # A second listener, used only as the tunnel's origin. EVERY request must carry the persistent secret from
    # data/ctrl_token (X-Ctrl-Token header, or the cookie set by a one-time ?t= login); the local listener above is
    # untouched. Never log the secret or write it to history.
    def remote_token(self):
        f = self.data_dir / "ctrl_token"
        try:
            tok = f.read_text().strip()
            if len(tok) >= 20:
                return tok
        except OSError:
            pass
        tok = secrets.token_urlsafe(32)
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(tok)
        os.chmod(f, 0o600)
        return tok

    @staticmethod
    def _same(a, b):
        return hmac.compare_digest(str(a).encode(), str(b).encode())

    SEC_HEADERS = {"Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff",
                   "Content-Security-Policy": "default-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"}
    MAX_BODY = 65536
    MAX_READER_BODY = 40 * 1024 * 1024  # a PDF
    MAX_CHAT_BODY = 8 * 1024 * 1024  # /api/chat and /api/transcribe may carry one base64 file of up to 5 MB

    def named_host(self):
        """Stable hostname of a named Cloudflare tunnel (data/ctrl_tunnel_named.json {"name","hostname"}), if configured."""
        try:
            return str(json.loads((self.data_dir / "ctrl_tunnel_named.json").read_text()).get("hostname", "")).lower()
        except (OSError, ValueError, AttributeError):
            return ""

    def _host_ok(self, host):
        h = (host or "").split(":")[0].lower()
        return h in ("127.0.0.1", "localhost") or h.endswith(".trycloudflare.com") or h.endswith(".ts.net") or (bool(self.named_host()) and h == self.named_host())

    def _locked(self):
        now = time.monotonic()
        self._fails = [t for t in getattr(self, "_fails", []) if now - t < 60]
        return len(self._fails) >= 10

    def handle_remote(self, method, path, query, headers, body=None):
        """Returns (status, content-type, bytes, extra_headers). Auth is checked before anything else."""
        code, ctype, data, extra = self._remote(method, path, query, headers, body)
        return code, ctype, data, {**self.SEC_HEADERS, **extra}

    def _json(self, code, obj, extra=None):
        return code, "application/json", json.dumps(obj).encode(), extra or {}

    def _fail(self):
        self._fails = getattr(self, "_fails", []) + [time.monotonic()]
        time.sleep(0.5)  # slow down guessing

    def _remote(self, method, path, query, headers, body):
        host = headers.get("Host") or ""
        if not self._host_ok(host):
            return 421, "application/json", b'{"error":"bad host"}', {}
        if self._locked():  # brute-force guard: 10 failures a minute, then everything waits
            return 429, "application/json", b'{"error":"too many attempts"}', {"Retry-After": "60"}
        rp_id = host.split(":")[0].lower()
        local = rp_id in ("127.0.0.1", "localhost")
        cookie = SimpleCookie(headers.get("Cookie") or "")
        ck = cookie["ctrl_auth"].value if "ctrl_auth" in cookie else ""
        tok = self.remote_token()
        authed = by_passkey = by_token = False
        if ck.startswith("p."):  # passkey session
            authed = by_passkey = self.passkeys.session_ok(ck[2:])
        else:
            got = headers.get("X-Ctrl-Token") or ck
            authed = by_token = bool(got) and self._same(got, tok) and self.passkeys.token_login_enabled(rp_id)
        if not authed and headers.get("X-Vibi-App"):  # the paired Vibi app (ctrl_app); no cookie, no browser
            authed = ctrl_app.key_ok(self.data_dir, headers.get("X-Vibi-App"))
            if authed and not local:
                ctrl_app.seen(self.data_dir, rp_id)
        origin = headers.get("Origin")
        same_origin = bool(origin) and urlparse(origin).netloc == host and (local or urlparse(origin).scheme == "https")
        if method != "GET" and origin and urlparse(origin).netloc != host:  # CSRF: same-origin only
            if authed or path.startswith("/api/passkey/"):
                return self._json(403, {"error": "cross-origin"})

        if path == "/passkey.js" and method == "GET":
            return 200, "application/javascript", JS.encode(), {"Cache-Control": "no-store"}
        if path == "/api/passkey/login/options" and method == "POST":
            return self._json(200, self.passkeys.login_options(rp_id), {"Cache-Control": "no-store"})
        if path == "/api/passkey/login/verify" and method == "POST":
            try:
                if not same_origin:
                    raise ValueError("origin")
                body = body or {}
                sid = self.passkeys.login_verify(rp_id, origin, body.get("cid", ""), body.get("credential") or {})
            except Exception:
                self._fail()
                return self._json(401, {"error": "passkey login failed"})
            return self._json(200, {"ok": True}, {"Set-Cookie": f"ctrl_auth=p.{sid}; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=604800",
                                                  "Cache-Control": "no-store"})
        if path == "/api/app-pair" and method == "POST" and not local:  # the Vibi app trades its one-time code, over https
            code, answer = self.pairing.redeem((body or {}).get("code") if isinstance(body, dict) else None)
            if code != 200:
                self._fail()
            else:
                ctrl_app.seen(self.data_dir, rp_id)
            return self._json(code, answer, {"Cache-Control": "no-store"})
        if path == "/app-pair" and method == "GET" and query.get("t") and not local:
            # the remote link with /app-pair: the same one-time login as "/", then the pairing page (only while token
            # login is on for this host, i.e. it has no passkey yet; after that a passkey sign-in is needed)
            if self._same(query["t"], tok) and self.passkeys.token_login_enabled(rp_id):
                return 302, "text/plain", b"", {"Location": "/app-pair", "Set-Cookie": f"ctrl_auth={tok}; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=604800"}
            self._fail()
        if path == "/app-pair" and method == "GET":
            if not (by_passkey or by_token):  # a browser signed in to Ctrl pairs a device, never the app key
                # the sign-in page itself: after the passkey it comes back here (passkey.js)
                return 401, "text/html", LOGIN_HTML.replace(b"<h1>Vibi Ctrl</h1>", b"<h1>Pair the Vibi app</h1><p>Sign in with your passkey first.</p>"), {"Cache-Control": "no-store"}
            if local:
                return 403, "text/html", APP_PAIR_HTML.replace(b"__BODY__", b"<p>Open this page on the iPhone, through the remote link.</p>"), {"Cache-Control": "no-store"}
            link = "vibi://pair?" + urlencode({"u": f"https://{rp_id}", "c": self.pairing.new_code()})
            body_html = (f"<p>Tap to pair the Vibi app on this iPhone. The link works once, for 2 minutes.</p>"
                         f"<p><a class='go' href='{link}'>Open in Vibi</a></p>"
                         f"<p>If the app does not open: <button id=c>Copy link</button>, then in the app's Reader tab tap "
                         f"<b>Pair with your Mac</b>.</p><p id=m></p>"
                         f"<script>document.getElementById('c').onclick=async()=>{{try{{await navigator.clipboard.writeText('{link}');"
                         f"document.getElementById('m').textContent='Copied'}}catch(e){{document.getElementById('m').textContent='Could not copy'}}}}</script>").encode()
            return 200, "text/html", APP_PAIR_HTML.replace(b"__BODY__", body_html), {"Cache-Control": "no-store"}
        if authed and path.startswith("/api/passkey/"):
            body = body or {}
            if path == "/api/passkey/status" and method == "GET":
                return self._json(200, {"count": self.passkeys.count(rp_id), "token_login": self.passkeys.token_login_enabled(rp_id), "rp_id": rp_id},
                                  {"Cache-Control": "no-store"})
            if method == "POST" and path == "/api/passkey/register/options":
                return self._json(200, self.passkeys.register_options(rp_id), {"Cache-Control": "no-store"})
            if method == "POST" and path == "/api/passkey/register/verify":
                try:
                    if not same_origin:
                        raise ValueError("origin")
                    self.passkeys.register_verify(rp_id, origin, body.get("cid", ""), body.get("credential") or {}, str(body.get("name", "")))
                except Exception:
                    return self._json(400, {"error": "passkey registration failed"})
                # token login is now off, so this browser (perhaps signed in with the token) moves to a passkey session
                return self._json(200, {"ok": True}, {"Set-Cookie": f"ctrl_auth=p.{self.passkeys.new_session()}; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=604800",
                                                      "Cache-Control": "no-store"})
            if method == "POST" and path == "/api/passkey/token-login":
                ok = self.passkeys.set_token_login(rp_id, bool(body.get("enabled")))
                return self._json(200 if ok else 409, {"ok": ok, "error": None if ok else "register a passkey on this host first"})
            return self._json(404, {"error": "not found"})
        if authed:
            q = {k: v for k, v in query.items() if k != "t"}
            q["t"] = self.token  # internal per-run token, never trusted from the client
            q["remote"] = "1"  # file names stay on this Mac: the search skips the file index for remote requests
            code, ctype, data = self.handle(method, path, q, body)
            if path == "/" and code == 200:
                data = data.replace(b"</body>", b'<script src="/passkey.js"></script></body>', 1)
            return code, ctype, data, {"Cache-Control": "no-store"}
        if method == "GET" and path == "/" and query.get("t") and self._same(query["t"], tok) and self.passkeys.token_login_enabled(rp_id):
            # one-time login: set the cookie, then redirect so the secret leaves the URL
            return 302, "text/plain", b"", {"Location": "/", "Set-Cookie": f"ctrl_auth={tok}; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=604800"}
        if method == "GET" and path == "/" and not query.get("t") and not headers.get("X-Ctrl-Token"):
            return 401, "text/html", LOGIN_HTML, {"Cache-Control": "no-store"}  # nothing to guess: the sign-in page costs no failure
        self._fail()
        return 401, "application/json", b'{"error":"unauthorized"}', {}

    def start_remote(self, port=0):
        """Serve the remote listener on `port` (0 = any free one); OSError when that port is taken."""
        if self.tunnel_httpd:
            if port and port != self.tunnel_port:
                raise OSError("the remote listener already runs on another port")
            return self.tunnel_port
        panel = self

        class H(BaseHTTPRequestHandler):
            def _go(self, method):
                u = urlparse(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                body = None
                if method == "POST":
                    n = int(self.headers.get("Content-Length") or 0)
                    reader = u.path.startswith("/reader/")
                    limit = panel.MAX_READER_BODY if reader else panel.MAX_CHAT_BODY if u.path in ("/api/chat", "/api/transcribe") else panel.MAX_BODY
                    if n > limit:
                        self.send_response(413)
                        self.send_header("Content-Length", "0")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        self.close_connection = True
                        return
                    if reader:
                        body = self.rfile.read(n)
                    else:
                        try:
                            body = json.loads(self.rfile.read(n) or b"{}")
                        except ValueError:
                            body = {}
                code, ctype, data, extra = panel.handle_remote(method, u.path, q, self.headers, body)
                code, data, more = _media_range(u.path, self.headers, code, data)
                extra = {**extra, **more}
                self.send_response(code)
                self.send_header("Content-Type", ctype + "; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                for k, v in extra.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self._go("GET")

            def do_POST(self):
                self._go("POST")

            def log_message(self, *a):
                pass

        self.remote_token()
        self.tunnel_httpd = ThreadingHTTPServer(("127.0.0.1", port), H)
        self.tunnel_port = self.tunnel_httpd.server_address[1]
        ctrl_app.publish_port(self.data_dir, self.tunnel_port)  # for the Mac's Reader overlay (127.0.0.1 only)
        threading.Thread(target=self.tunnel_httpd.serve_forever, daemon=True).start()
        return self.tunnel_port

    def stop_remote(self):
        if self.tunnel_httpd:
            self.tunnel_httpd.shutdown()
            self.tunnel_httpd.server_close()
            self.tunnel_httpd, self.tunnel_port = None, None

    def url(self):
        return f"http://127.0.0.1:{self.port}/?t={self.token}"

    def open(self, tab=None, to=None):
        if self.httpd is None:
            self.start()
        webbrowser.open(self.url() + (f"&to={to}" if to else "") + (f"#{tab}" if tab else ""))

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()


def _open_tunnel(tunnel, browse, settle, tries=60) -> bool:
    """Open the running tunnel's address in the browser; False when there is none to open. A new address needs a few
    seconds before it answers, one kept over a restart does not."""
    for _ in range(tries):
        if tunnel.url or not tunnel.running():
            break
        time.sleep(0.5)
    if not tunnel.url:
        return False
    if not tunnel.kept:
        time.sleep(settle)
    link = tunnel.link()  # carries the login token only while this address has no passkey
    return bool(link) and bool(browse(link))


def open_on_start(panel, env=os.environ, delay=1.0, tunnel=None, browse=webbrowser.open, settle=8.0):
    """Open a fresh panel tab shortly after the app starts: the tunnel's address, or the local panel when there is no
    tunnel. VIBI_CTRL_ON_START=0 turns it off. Returns the timer, or None when it is off."""
    if env.get("VIBI_CTRL_ON_START", "1") == "0":
        return None

    def show():
        if tunnel is None or not _open_tunnel(tunnel, browse, settle):
            panel.open()

    timer = threading.Timer(delay, show)
    timer.daemon = True
    timer.start()
    return timer


def register_hotkeys(callback, combos=(("Ctrl+I", MOD_CTRL), ("Ctrl+Option+I", ALT_MODS))):
    """Global hotkeys through Carbon RegisterEventHotKey (no Accessibility permission needed), one shared handler.
    Returns {name: armed}. Call on the main thread before the AppKit run loop starts."""
    result = {n: False for n, _ in combos}
    try:
        carbon = ctypes.CDLL(ctypes.util.find_library("Carbon"))
        EventTypeSpec = type("EventTypeSpec", (ctypes.Structure,), {"_fields_": [("eventClass", ctypes.c_uint32), ("eventKind", ctypes.c_uint32)]})
        HotKeyID = type("HotKeyID", (ctypes.Structure,), {"_fields_": [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]})
        HANDLER = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
        last = [0.0]

        @HANDLER
        def handler(_next, _event, _data):
            try:
                if time.monotonic() - last[0] > 0.5:  # one press, one open
                    last[0] = time.monotonic()
                    callback()
            except Exception:
                pass
            return 0

        register_hotkeys._keep = handler  # keep the ctypes callback alive
        spec = EventTypeSpec(0x6B657962, 5)  # 'keyb', kEventHotKeyPressed
        carbon.GetApplicationEventTarget.restype = ctypes.c_void_p
        carbon.InstallEventHandler.argtypes = [ctypes.c_void_p, HANDLER, ctypes.c_uint32, ctypes.POINTER(EventTypeSpec), ctypes.c_void_p, ctypes.c_void_p]
        target = carbon.GetApplicationEventTarget()
        if carbon.InstallEventHandler(target, handler, 1, ctypes.byref(spec), None, None) != 0:
            return result
        carbon.RegisterEventHotKey.argtypes = [ctypes.c_uint32, ctypes.c_uint32, HotKeyID, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
        for n, (name, mods) in enumerate(combos, 1):
            ref = ctypes.c_void_p()
            result[name] = carbon.RegisterEventHotKey(KEY_I, mods, HotKeyID(0x76436C, n), target, 0, ctypes.byref(ref)) == 0
    except Exception:
        pass
    return result
