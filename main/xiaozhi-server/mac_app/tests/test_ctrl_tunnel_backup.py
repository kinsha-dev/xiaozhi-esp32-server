from mac_app import ctrl_tunnel
from mac_app.ctrl import CtrlPanel

TS = "https://mac.tail1.ts.net"


def make(tmp_path, monkeypatch, funnel=TS):
    panel = CtrlPanel(tmp_path, tmp_path, lambda t: True)
    t = ctrl_tunnel.Tunnel(panel, tmp_path)
    monkeypatch.setattr(ctrl_tunnel, "tailscale_binary", lambda: "ts")
    monkeypatch.setattr(ctrl_tunnel, "funnel_url", lambda port, *a, **k: funnel)
    monkeypatch.setattr(ctrl_tunnel, "funnel_off", lambda *a, **k: None)
    monkeypatch.setattr(ctrl_tunnel._Funnel, "poll", lambda self: None)
    monkeypatch.setattr(ctrl_tunnel._Funnel, "terminate", lambda self: None)
    return t


class Old:
    pid = 1
    killed = False

    def poll(self):
        return None

    def terminate(self):
        Old.killed = True


def test_without_cloudflared_start_is_an_error_and_never_uses_tailscale(tmp_path, monkeypatch):
    t = make(tmp_path, monkeypatch)
    monkeypatch.setattr(t, "binary", lambda: None)
    assert not t.start() and "cloudflared" in t.error and t.proc is None


def test_funnel_command_moves_from_cloudflare_to_tailscale(tmp_path, monkeypatch):
    t = make(tmp_path, monkeypatch)
    old = Old()
    t.proc, t.url = old, "https://x.trycloudflare.com"
    (tmp_path / "ctrl_tunnel.cmd").write_text("funnel")
    t.poll_cmd()
    assert Old.killed and t.url == TS and isinstance(t.proc, ctrl_tunnel._Funnel) and t.error is None
    t.stop()


def test_funnel_that_is_not_available_leaves_cloudflare_and_says_so(tmp_path, monkeypatch):
    t = make(tmp_path, monkeypatch, funnel=None)
    old = Old()
    t.proc, t.url = old, "https://x.trycloudflare.com"
    assert not t.funnel() and t.proc is old and t.url == "https://x.trycloudflare.com" and "Funnel" in t.error
