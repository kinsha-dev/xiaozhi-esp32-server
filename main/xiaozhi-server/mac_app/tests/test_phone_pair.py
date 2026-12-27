import json
from pathlib import Path
from types import SimpleNamespace

from mac_app import phone_pair


def fake_devicectl(devices, launch_rc=0, seen=None):
    def run(cmd, env=None, **_):
        if cmd[2:4] == ["list", "devices"]:
            Path(cmd[-1]).write_text(json.dumps({"result": {"devices": devices}}))
            return SimpleNamespace(returncode=0)
        seen.append((cmd, env.get("DEVICECTL_CHILD_VIBI_PAIR")))
        return SimpleNamespace(returncode=launch_rc)
    return run


IPHONE = {"hardwareProperties": {"platform": "iOS", "udid": "U1"}, "connectionProperties": {"pairingState": "paired"}}


def test_the_link_rides_in_the_child_environment_not_the_command_line():
    seen = []
    assert phone_pair.send("https://a-b.trycloudflare.com/", lambda: "Code_1", run=fake_devicectl([IPHONE], seen=seen)) is None
    cmd, env = seen[0]
    assert env == "vibi://pair?u=https%3A%2F%2Fa-b.trycloudflare.com&c=Code_1"
    assert "Code_1" not in " ".join(cmd) and cmd[-1] == phone_pair.BUNDLE and "--terminate-existing" in cmd


def test_no_phone_or_no_tunnel_says_so():
    assert "No paired iPhone" in phone_pair.send("https://a.com", lambda: "c", run=fake_devicectl([]))
    assert "not running" in phone_pair.send(None, lambda: "c", run=fake_devicectl([IPHONE], seen=[]))
    assert "did not start" in phone_pair.send("https://a.com", lambda: "c", run=fake_devicectl([IPHONE], launch_rc=1, seen=[]))


def test_follow_sends_once_per_new_address_and_retries_a_failure():
    urls = iter(["https://one", "https://one", "https://two", "https://two", "https://two", "https://two"])
    got = []
    answers = iter([None, "No paired iPhone found", None])

    def send(url, _):
        got.append(url)
        return next(answers)

    phone_pair.follow(lambda: next(urls, "https://two"), None, kept_at_start=False, every=30, retry=60,
                      send=send, sleep=lambda _: None, rounds=6)
    assert got == ["https://one", "https://two", "https://two"]


def test_a_phone_away_gets_the_link_at_the_health_check_pace_once_back():
    sent_at, now = [], [0]
    answers = iter(["No paired iPhone found"] * 4 + [None])

    def send(url, _):
        sent_at.append(now[0])
        return next(answers)

    def sleep(s):
        now[0] += s

    phone_pair.follow(lambda: "https://one", None, every=60, retry=60, tries=2, slow=300, send=send, sleep=sleep, rounds=40)
    # two quick tries a minute apart, then one every 5 minutes until the phone is back; none after it got the link
    assert sent_at == [0, 60, 360, 660, 960]


def test_a_kept_address_at_start_is_not_resent():
    got = []
    phone_pair.follow(lambda: "https://one", None, kept_at_start=True, send=lambda u, _: got.append(u), sleep=lambda _: None, rounds=3)
    assert got == []


def test_the_command_file_asks_for_a_send_now(tmp_path):
    ask = tmp_path / "pair_phone.cmd"
    got = []
    ticks = iter([lambda: None, lambda: ask.write_text("send"), lambda: None])
    phone_pair.follow(lambda: "https://one", None, kept_at_start=True, send=lambda u, _: got.append(u),
                      sleep=lambda _: next(ticks)(), rounds=3, ask=ask)
    assert got == ["https://one"] and not ask.exists()
    assert json.loads((tmp_path / "pair_phone.json").read_text())["ok"] is True


def test_the_health_check_resends_only_while_the_app_is_on_another_address():
    sent_at, now, host = [], [0], ["old.trycloudflare.com"]

    def send(url, _):
        sent_at.append(now[0])
        return None if now[0] >= 600 else "No paired iPhone found"

    def sleep(s):
        now[0] += s
        if now[0] >= 700:
            host[0] = "one.trycloudflare.com"  # the relaunched app paired through the new address

    phone_pair.follow(lambda: "https://one.trycloudflare.com", None, kept_at_start=True, every=60, slow=300,
                      send=send, sleep=sleep, rounds=30, app_host=lambda: host[0])
    # kept address, but the app is behind: each health check (every 5 min) sends until the app uses the new one
    assert sent_at == [300, 600]


def test_an_app_on_the_current_address_is_left_alone():
    got = []
    phone_pair.follow(lambda: "https://one.trycloudflare.com", None, kept_at_start=True, every=60, slow=300,
                      send=lambda u, _: got.append(u), sleep=lambda _: None, rounds=30,
                      app_host=lambda: "one.trycloudflare.com")
    assert got == []


def test_the_mac_notes_the_address_the_app_came_through(tmp_path):
    from mac_app import ctrl_app
    assert ctrl_app.last_host(tmp_path) is None
    ctrl_app.seen(tmp_path, "One.trycloudflare.com:443")
    assert ctrl_app.last_host(tmp_path) == "one.trycloudflare.com"
    assert oct((tmp_path / ctrl_app.SEEN_FILE).stat().st_mode & 0o777) == "0o600"


def test_a_hanging_iphone_is_a_problem_not_a_crash():
    def run(cmd, **kw):
        raise phone_pair.subprocess.TimeoutExpired(cmd, kw.get("timeout"))
    assert "did not answer" in phone_pair.send("https://a.trycloudflare.com", lambda: "c", run=run)


def test_the_loop_keeps_going_after_a_send_blows_up():
    calls = []
    def send(url, code):
        calls.append(url)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return None
    urls = iter(["https://a.example"] * 3 + ["https://b.example"] * 10)
    phone_pair.follow(lambda: next(urls), lambda: "c", every=15, retry=15, tries=3, send=send, sleep=lambda s: None, rounds=8)
    assert calls[:2] == ["https://a.example", "https://a.example"] and "https://b.example" in calls
