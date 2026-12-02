from mac_app import ctrl_tunnel
from mac_app.ctrl import CtrlPanel

TS = "https://mac.tail1.ts.net"


def make(tmp_path, monkeypatch):
    panel = CtrlPanel(tmp_path, tmp_path, lambda t: True)
    t = ctrl_tunnel.Tunnel(panel, tmp_path)
    monkeypatch.setattr(ctrl_tunnel, "tailscale_binary", lambda: "ts")
    monkeypatch.setattr(ctrl_tunnel, "funnel_url", lambda port, *a, **k: TS)
    monkeypatch.setattr(ctrl_tunnel._Funnel, "poll", lambda self: None)
    monkeypatch.setattr(ctrl_tunnel._Funnel, "terminate", lambda self: None)
    return t


def test_without_cloudflared_the_tailscale_funnel_is_used(tmp_path, monkeypatch):
    t = make(tmp_path, monkeypatch)
    monkeypatch.setattr(t, "binary", lambda: None)
    assert t.start() and t.url == TS and t.running() and isinstance(t.proc, ctrl_tunnel._Funnel)
    t.stop()


def test_no_cloudflared_and_no_funnel_is_an_error(tmp_path, monkeypatch):
    t = make(tmp_path, monkeypatch)
    monkeypatch.setattr(t, "binary", lambda: None)
    monkeypatch.setattr(ctrl_tunnel, "funnel_url", lambda port, *a, **k: None)
    assert not t.start() and "cloudflared" in t.error


def test_an_expired_cloudflare_tunnel_moves_to_the_funnel(tmp_path, monkeypatch):
    t = make(tmp_path, monkeypatch)

    class Old:
        killed = False
        pid = 1

        def poll(self):
            return None

        def terminate(self):
            Old.killed = True

    old = Old()
    t.proc, t.url = old, "https://x.trycloudflare.com"
    assert t._backup(old, 5555) and Old.killed and t.url == TS and isinstance(t.proc, ctrl_tunnel._Funnel)
    t.stop()


def test_a_funnel_that_is_not_available_leaves_the_cloudflare_tunnel(tmp_path, monkeypatch):
    t = make(tmp_path, monkeypatch)
    monkeypatch.setattr(ctrl_tunnel, "funnel_url", lambda port, *a, **k: None)

    class Old:
        pid = 1

        def poll(self):
            return None

    old = Old()
    t.proc, t.url = old, "https://x.trycloudflare.com"
    assert not t._backup(old, 5555) and t.proc is old and t.url == "https://x.trycloudflare.com"
