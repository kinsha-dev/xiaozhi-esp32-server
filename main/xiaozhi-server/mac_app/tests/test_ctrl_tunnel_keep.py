import json
import time

from mac_app import ctrl_tunnel
from mac_app.ctrl import CtrlPanel

URL = "https://kept-one.trycloudflare.com"


def fake_cloudflared(tmp_path):
    exe = tmp_path / "cloudflared"
    exe.write_text(f"#!/bin/sh\necho '{URL}' >&2\nwhile :; do sleep 1; done\n")
    exe.chmod(0o755)
    return str(exe)


def make(tmp_path, monkeypatch, exe):
    # the fake is a shell script, so ps names the shell first: compare the arguments only
    monkeypatch.setattr(ctrl_tunnel, "tailscale_binary", lambda: None)  # never touch the real Tailscale
    real = ctrl_tunnel._command_of
    monkeypatch.setattr(ctrl_tunnel, "_command_of", lambda pid: real(pid).removeprefix("/bin/sh "))
    panel = CtrlPanel(tmp_path, tmp_path, lambda t: True)
    t = ctrl_tunnel.Tunnel(panel, tmp_path)
    monkeypatch.setattr(t, "binary", lambda: exe)
    return t


def wait_url(t):
    for _ in range(100):
        if t.url:
            return t.url
        time.sleep(0.1)


def test_restart_takes_over_the_running_tunnel_and_stop_ends_it(tmp_path, monkeypatch):
    exe = fake_cloudflared(tmp_path)
    first = make(tmp_path, monkeypatch, exe)
    copied = []
    ctrl_tunnel.start_on_launch(first, copied.append, env={}).join(10)
    proc, port = first.proc, first.panel.tunnel_port
    try:
        assert first.url == URL and not first.kept and copied and copied[0].startswith(URL + "/?t=")
        first.panel.stop_remote()  # the app goes away; cloudflared stays
        second = make(tmp_path, monkeypatch, exe)
        assert ctrl_tunnel.start_on_launch(second, copied.append, env={}) is None
        assert second.kept and second.url == URL and second.panel.tunnel_port == port and second.running()
        assert len(copied) == 1 and json.loads((tmp_path / "ctrl_tunnel.json").read_text())["url"] == URL
        second.stop()
        assert proc.wait(5) is not None and not (tmp_path / "ctrl_tunnel_proc.json").exists()
    finally:
        proc.kill()
        proc.wait(5)


def test_another_process_with_the_saved_id_is_left_alone(tmp_path, monkeypatch):
    import os
    (tmp_path / "ctrl_tunnel_proc.json").write_text(json.dumps({"pid": os.getpid(), "port": 1, "url": URL}))
    t = make(tmp_path, monkeypatch, fake_cloudflared(tmp_path))
    try:
        assert t.start() and not t.kept and wait_url(t) == URL and t.proc.pid != os.getpid()
    finally:
        t.stop()


def test_it_can_be_turned_off(tmp_path, monkeypatch):
    t = make(tmp_path, monkeypatch, fake_cloudflared(tmp_path))
    assert ctrl_tunnel.start_on_launch(t, print, env={"VIBI_TUNNEL_ON_START": "0"}) is None and not t.running()
