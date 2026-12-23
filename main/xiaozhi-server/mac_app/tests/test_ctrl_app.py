"""The Vibi app's key, passkey-only pairing over https, and the sealed address on the Wi-Fi."""
import json
import os
import secrets
import stat

from mac_app import ctrl_app
from mac_app.ctrl import CtrlPanel

HOST = {"Host": "abc.trycloudflare.com"}


def panel(tmp_path):
    p = CtrlPanel(tmp_path, tmp_path, lambda t: True)
    p.passkeys.session_ok = lambda sid: sid == "good"  # a passkey session, without a real authenticator
    return p


def test_the_remote_login_link_with_app_pair_signs_in_and_pairs(tmp_path):
    p = panel(tmp_path)
    tok = p.remote_token()
    # the remote link + /app-pair: one-time login, then the pairing page, with the secret out of the URL
    code, _, _, extra = p.handle_remote("GET", "/app-pair", {"t": tok}, HOST)
    assert code == 302 and extra["Location"] == "/app-pair" and f"ctrl_auth={tok}" in extra["Set-Cookie"]
    code, _, html, _ = p.handle_remote("GET", "/app-pair", {}, {**HOST, "Cookie": f"ctrl_auth={tok}"})
    assert code == 200 and b"vibi://pair?u=https%3A%2F%2Fabc.trycloudflare.com&c=" in html
    assert p.handle_remote("GET", "/app-pair", {"t": "wrong"}, HOST)[0] == 401
    # the app's own key never pairs another device
    assert b"vibi://" not in p.handle_remote("GET", "/app-pair", {}, {**HOST, "X-Vibi-App": "x"})[2]


def test_pairing_needs_a_passkey_once_the_address_has_one(tmp_path):
    p = panel(tmp_path)
    tok = p.remote_token()
    p.passkeys.token_login_enabled = lambda rp_id: False  # a passkey was registered for this address
    assert p.handle_remote("GET", "/app-pair", {"t": tok}, HOST)[0] == 401
    code, _, html, _ = p.handle_remote("GET", "/app-pair", {}, {**HOST, "X-Ctrl-Token": tok})
    assert code == 401 and b"Sign in with passkey" in html and b"vibi://" not in html  # signs in right here
    code, _, html, _ = p.handle_remote("GET", "/app-pair", {}, {**HOST, "Cookie": "ctrl_auth=p.bad"})
    assert code == 401 and b"vibi://" not in html
    code, _, html, _ = p.handle_remote("GET", "/app-pair", {}, {**HOST, "Cookie": "ctrl_auth=p.good"})
    assert code == 200 and b"vibi://pair?u=https%3A%2F%2Fabc.trycloudflare.com&amp;c=" not in html  # not escaped twice
    assert b"vibi://pair?u=https%3A%2F%2Fabc.trycloudflare.com&c=" in html


def test_the_code_works_once_and_the_key_opens_ctrl(tmp_path):
    p = panel(tmp_path)
    p.handle_remote("GET", "/app-pair", {}, {**HOST, "Cookie": "ctrl_auth=p.good"})
    c = p.pairing.code
    assert p.handle_remote("POST", "/api/app-pair", {}, {"Host": "127.0.0.1"}, {"code": c})[0] != 200  # https only
    code, _, data, _ = p.handle_remote("POST", "/api/app-pair", {}, HOST, {"code": c})
    got = json.loads(data)
    k = got["key"]
    assert code == 200 and len(k) >= 32 and got["wifi"].endswith(":8769")
    assert stat.S_IMODE(os.stat(tmp_path / "vibi_app_key").st_mode) == 0o600
    p._fails = []
    assert p.handle_remote("POST", "/api/app-pair", {}, HOST, {"code": c})[0] == 403  # used up
    p._fails = []
    assert p.handle_remote("GET", "/api/history", {"kind": "actions"}, {**HOST, "X-Vibi-App": "nope"})[0] == 401
    p._fails = []
    assert p.handle_remote("GET", "/api/history", {"kind": "actions"}, {**HOST, "X-Vibi-App": k})[0] == 200
    assert ctrl_app.rotate(tmp_path) != k
    p._fails = []
    assert p.handle_remote("GET", "/api/history", {"kind": "actions"}, {**HOST, "X-Vibi-App": k})[0] == 401


def test_codes_expire_and_wrong_guesses_end_them(tmp_path):
    now = [0.0]
    pr = ctrl_app.Pairing(tmp_path, clock=lambda: now[0])
    c = pr.new_code()
    now[0] = 121
    assert pr.redeem(c)[0] == 403
    c = pr.new_code()
    for _ in range(ctrl_app.PAIR_TRIES):
        assert pr.redeem("guess")[0] == 403
    assert pr.redeem(c)[0] == 403


def test_the_wifi_answer_is_sealed_and_only_on_the_local_network(tmp_path):
    (tmp_path / "ctrl_tunnel.json").write_text(json.dumps({"running": True, "url": "https://abc.trycloudflare.com"}))
    pr = ctrl_app.Pairing(tmp_path, url=lambda: ctrl_app.tunnel_url(tmp_path))
    n = secrets.token_hex(16)
    assert pr.handle("GET", "/vibi-app/where", {"n": n}, "192.168.1.5")[0] == 404  # nobody paired yet
    k = ctrl_app.key(tmp_path, create=True)
    code, ans = pr.handle("GET", "/vibi-app/where", {"n": n}, "192.168.1.5")
    assert code == 200 and set(ans) == {"box"} and "trycloudflare" not in json.dumps(ans)
    assert ctrl_app.unseal(k, n, ans["box"]) == "https://abc.trycloudflare.com"
    assert ctrl_app.unseal(k, "another" + n, ans["box"]) is None  # an old answer replayed for a new question
    assert ctrl_app.unseal("x" * 40, n, ans["box"]) is None
    assert pr.handle("GET", "/vibi-app/where", {"n": n}, "8.8.8.8")[0] == 403
    assert pr.handle("POST", "/vibi-app/pair", {}, "192.168.1.5", b'{"code":"1"}')[0] == 404  # no pairing on the Wi-Fi
    assert pr.handle("GET", "/vibi-app/where", {"n": "short"}, "192.168.1.5")[0] == 400


def test_fixed_vector_for_the_app():
    """chart-overlay/src/crypto.rs opens this very box (same key, nonce and address)."""
    box = "AAECAwQFBgcICQoLDA0ODxW8Rer5A7J8yQ7VgsWtxvTkbPII4KQejxTtNp5oXHf2bm4DmJKlh7J/hDrbX54jWzwhlodPTg2ziF7mtIKgozQ="
    assert ctrl_app.unseal("k" * 43, "n" * 32, box) == "https://abc.trycloudflare.com"


def test_the_board_route_lists_newest_first(tmp_path, monkeypatch):
    mod = tmp_path / "message_board.py"
    mod.write_text("def messages(d):\n    return [{'id': str(i), 'ts': i, 'channel': 'videos' if i % 2 else None, 'body': 'b'} for i in range(5)]\n")
    monkeypatch.setenv("VIBI_MESSAGE_BOARD", str(mod))
    p = panel(tmp_path)
    got = json.loads(p.handle("GET", "/board/api/messages", {"t": p.token, "limit": "2"})[2])
    assert [m["id"] for m in got["messages"]] == ["4", "3"] and got["more"]
    assert dict(got["channels"]) == {"general": 3, "videos": 2}
    got = json.loads(p.handle("GET", "/board/api/messages", {"t": p.token, "channel": "videos", "before": "3"})[2])
    assert [m["id"] for m in got["messages"]] == ["1"]
    assert p.handle("GET", "/board/api/messages", {})[0] == 403


def test_the_pair_link_is_the_remote_link_with_app_pair():
    from mac_app.ctrl_tunnel import Tunnel

    t = Tunnel.__new__(Tunnel)
    t.link = lambda: "https://abc.trycloudflare.com/?t=SECRET"
    assert t.pair_link() == "https://abc.trycloudflare.com/app-pair?t=SECRET"
    t.link = lambda: "https://abc.trycloudflare.com"  # a passkey on this address: no token in the link
    assert t.pair_link() == "https://abc.trycloudflare.com/app-pair"
    t.link = lambda: None
    assert t.pair_link() is None
