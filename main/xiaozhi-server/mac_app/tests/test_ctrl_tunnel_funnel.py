import subprocess
from types import SimpleNamespace

from mac_app import ctrl_tunnel as ct


def fake(out="", rc=0, exc=None):
    def run(cmd, **kw):
        if exc:
            raise exc
        return SimpleNamespace(stdout=out, returncode=rc)
    return run


def test_funnel_url_is_the_fixed_ts_net_address():
    out = "Available on the internet:\n\nhttps://mac.tail1234.ts.net/\n|-- / proxy http://127.0.0.1:5555\n"
    assert ct.funnel_url(5555, "ts", fake(out)) == "https://mac.tail1234.ts.net"


def test_funnel_url_is_none_when_not_enabled_or_missing_or_slow():
    assert ct.funnel_url(5555, "ts", fake("Funnel is not enabled on your tailnet.\n", rc=1)) is None
    assert ct.funnel_url(5555, "ts", fake("", exc=subprocess.TimeoutExpired("ts", 12))) is None
    assert ct.funnel_url(5555, "ts", fake("", exc=OSError())) is None


def test_funnel_process_follows_the_serve_status():
    f = ct._Funnel(5555, "ts", fake("https://x.ts.net\n|-- / proxy http://127.0.0.1:5555\n"))
    assert f.poll() is None
    g = ct._Funnel(5555, "ts", fake("No serve config\n"))
    assert g.poll() == 0
