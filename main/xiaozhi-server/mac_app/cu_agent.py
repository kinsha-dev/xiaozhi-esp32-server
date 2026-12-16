"""Runs the voice box's computer-use commands as a child of Vibi.app.

macOS attributes Screen Recording / Accessibility to the app that started the process. `bin/cu` is started by the
server (a bare Python), so the prompt said "Python". `server/cu_client.py` sends each command to this agent over a
private socket instead, and the agent runs it from inside Vibi.app, so the permission belongs to Vibi.
The safety rails stay in computer_use_exec.py; the agent only runs that one script with the given arguments.
"""
import json
import os
import socket
import subprocess
import threading
import time
from pathlib import Path

PY = "/Library/Frameworks/Python.framework/Versions/3.12/bin/python3"
EXEC = Path.home() / "esp/voice-note-box/server/computer_use_exec.py"
TIMEOUT_S = 300
MAX_ARGS = 50


def sock_path(data_dir) -> Path:
    return Path(data_dir) / "computer_use" / "agent.sock"


def run(request: dict) -> dict:
    argv = request.get("argv")
    if not isinstance(argv, list) or len(argv) > MAX_ARGS or not all(isinstance(a, str) for a in argv):
        return {"rc": 64, "out": "", "err": "bad request"}
    env = dict(os.environ)
    env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:/opt/homebrew/bin"  # launchd's PATH lacks /usr/sbin (screencapture)
    box = request.get("data")
    if isinstance(box, str):
        env["VOICE_BOX_DATA"] = box
    try:
        r = subprocess.run([PY, str(EXEC), *argv], capture_output=True, text=True, timeout=TIMEOUT_S, env=env)
        return {"rc": r.returncode, "out": r.stdout, "err": r.stderr}
    except subprocess.TimeoutExpired:
        return {"rc": 124, "out": "", "err": "timed out"}
    except OSError as e:
        return {"rc": 127, "out": "", "err": str(e)}


FREEFALL = Path.home() / "esp/freefall/.venv/bin/freefall"
FREEFALL_ENV = "FREEFALL_OPENAI_COMPATIBLE_BASE_URL"
FREEFALL_DENY = {"--no-confirm", "serve", "mcp", "--voice", "--voice-file"}
FREEFALL_TIMEOUT_S = 600


def _freefall_ok(argv, fenv) -> bool:
    """Only `freefall run ...` with the safety gate on, and at most the local-bridge URL in the environment."""
    if not isinstance(argv, list) or not argv or argv[0] != "run" or len(argv) > MAX_ARGS or not all(isinstance(a, str) for a in argv):
        return False
    if any(a in FREEFALL_DENY for a in argv):
        return False
    if not isinstance(fenv, dict) or set(fenv) - {FREEFALL_ENV}:
        return False
    url = fenv.get(FREEFALL_ENV, "")
    return not url or (isinstance(url, str) and url.startswith(("http://127.0.0.1:", "http://localhost:")))


def run_freefall(conn, request: dict) -> dict:
    """Run Freefall as a child of Vibi.app so Screen Recording / Accessibility belong to Vibi. Closing the socket stops it."""
    argv, fenv = request.get("freefall"), request.get("env") or {}
    if not _freefall_ok(argv, fenv):
        return {"rc": 64, "out": "", "err": "bad request"}
    if not FREEFALL.exists():
        return {"rc": 127, "out": "", "err": "freefall is not installed"}
    env = dict(os.environ)
    env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:/opt/homebrew/bin"
    env.update(fenv)
    try:
        p = subprocess.Popen([str(FREEFALL), *argv], stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                             text=True, env=env, start_new_session=True)
    except OSError as e:
        return {"rc": 127, "out": "", "err": str(e)}
    box = {}
    t = threading.Thread(target=lambda: box.update(zip(("out", "err"), p.communicate())), daemon=True)
    t.start()
    deadline = time.time() + FREEFALL_TIMEOUT_S
    conn.settimeout(0.3)
    while t.is_alive():
        if time.time() > deadline:
            break
        try:
            if conn.recv(1) == b"":  # the client went away (stop): stop Freefall too
                break
        except socket.timeout:
            continue
        except OSError:
            break
    if p.poll() is None:
        try:
            os.killpg(p.pid, 15)
        except OSError:
            pass
        t.join(5)
    return {"rc": p.returncode if p.returncode is not None else 124, "out": box.get("out", ""), "err": box.get("err", "")}


def _serve_one(conn) -> None:
    with conn:
        conn.settimeout(10)
        buf = b""
        while not buf.endswith(b"\n") and len(buf) < 65536:
            chunk = conn.recv(4096)
            if not chunk:
                break
            buf += chunk
        try:
            req = json.loads(buf.decode() or "{}")
            reply = run_freefall(conn, req) if isinstance(req, dict) and "freefall" in req else run(req)
        except ValueError:
            reply = {"rc": 64, "out": "", "err": "bad request"}
        conn.settimeout(None)
        conn.sendall((json.dumps(reply) + "\n").encode())


def start(data_dir) -> bool:
    """Listen on data/computer_use/agent.sock (owner only). Returns False when it cannot bind."""
    path = sock_path(data_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            path.unlink()
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(path))
        os.chmod(path, 0o600)
        srv.listen(4)
    except OSError as e:
        print(f"[cu-agent] not started: {e}", flush=True)
        return False

    def loop():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=_serve_one, args=(conn,), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()
    print(f"[cu-agent] computer use runs inside Vibi.app ({path})", flush=True)
    return True
