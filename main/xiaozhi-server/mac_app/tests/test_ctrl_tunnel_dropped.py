"""A quick tunnel Cloudflare has forgotten ("Tunnel not found" on every retry) is replaced by a new one."""
import json
import time

from mac_app import ctrl_tunnel
from mac_app.tests.test_ctrl_tunnel_keep import make, wait_url

OK = "INF Registered tunnel connection connIndex=0\n"
GONE = 'ERR Register tunnel error from server side error="Unauthorized: Tunnel not found" connIndex=0\n'


def test_dropped_needs_three_failures_after_the_last_good_connection():
    assert not ctrl_tunnel.dropped(OK)
    assert not ctrl_tunnel.dropped(OK + GONE * 2)
    assert ctrl_tunnel.dropped(OK + GONE * 3)
    assert not ctrl_tunnel.dropped(GONE * 5 + OK)  # it came back
    assert ctrl_tunnel.dropped(GONE * 3)


def test_a_dropped_tunnel_is_replaced_with_a_new_address(tmp_path, monkeypatch):
    n = tmp_path / "n"
    exe = tmp_path / "cloudflared"
    # the first run gets an address and is then forgotten by Cloudflare; the second keeps its address
    exe.write_text(
        "#!/bin/sh\n"
        f"if [ -f {n} ]; then echo 'https://second-one.trycloudflare.com' >&2; echo '{OK.strip()}' >&2;\n"
        f"else touch {n}; echo 'https://first-one.trycloudflare.com' >&2; for i in 1 2 3; do echo '{GONE.strip()}' >&2; done; fi\n"
        "while :; do sleep 1; done\n")
    exe.chmod(0o755)
    monkeypatch.setattr(ctrl_tunnel, "CHECK_EVERY", 0.2)
    t = make(tmp_path, monkeypatch, str(exe))
    try:
        assert t.start()
        first = t.proc
        assert wait_url(t)
        for _ in range(100):
            if t.url == "https://second-one.trycloudflare.com":
                break
            time.sleep(0.1)
        assert t.url == "https://second-one.trycloudflare.com" and t.proc is not first and t.running()
        assert first.poll() is not None  # the dropped one was ended
    finally:
        t.stop()


def test_two_failed_health_checks_replace_the_tunnel(tmp_path, monkeypatch):
    from mac_app.tests.test_ctrl_tunnel_keep import fake_cloudflared

    monkeypatch.setattr(ctrl_tunnel, "HEALTH_EVERY", 0.2)
    monkeypatch.setattr(ctrl_tunnel, "CHECK_EVERY", 999)
    t = make(tmp_path, monkeypatch, fake_cloudflared(tmp_path))
    answers = iter([True, False, True, False, False])  # a single miss is forgiven
    t._probe = lambda url: next(answers, True)
    try:
        assert t.start() and wait_url(t)
        first = t.proc
        for _ in range(100):
            if t.proc is not first and t.running():
                break
            time.sleep(0.1)
        assert t.proc is not first and first.poll() is not None
        assert json.loads((tmp_path / "ctrl_tunnel.json").read_text())["running"]
    finally:
        t.stop()


def test_a_healthy_check_reads_the_panels_reply(monkeypatch):
    assert not ctrl_tunnel.healthy("https://no-such-name.invalid", timeout=3)
