from mac_app.ctrl import CtrlPanel


def test_tailscale_funnel_hosts_pass_the_host_check():
    ok = CtrlPanel._host_ok
    stub = type("S", (), {"named_host": lambda self: ""})()
    assert ok(stub, "mac.tail1234.ts.net") and ok(stub, "mac.tail1234.ts.net:443")
    assert not ok(stub, "evil.example.com") and not ok(stub, "ts.net.evil.com")
