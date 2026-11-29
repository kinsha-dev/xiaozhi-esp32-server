"""Every start of the Mac app opens a fresh Vibi Ctrl tab."""
from pathlib import Path

from mac_app.ctrl import open_on_start


class Panel:
    opened = 0

    def open(self):
        self.opened += 1


def test_a_tab_opens_after_start():
    panel = Panel()
    open_on_start(panel, env={}, delay=0).join(2)
    assert panel.opened == 1


def test_it_can_be_turned_off():
    assert open_on_start(Panel(), env={"VIBI_CTRL_ON_START": "0"}) is None


def test_the_app_does_it():
    assert "open_on_start(panel, tunnel=tunnel)" in (Path(__file__).parents[1] / "app.py").read_text()


class LocalPanel:
    def __init__(self):
        self.local = 0

    def open(self):
        self.local += 1


class FakeTunnel:
    def __init__(self, url):
        self.url, self.kept = url, True

    def running(self):
        return bool(self.url)

    def link(self):
        return self.url


def test_the_tunnel_address_opens_instead_of_the_local_panel():
    panel, opened = LocalPanel(), []
    open_on_start(panel, env={}, delay=0, tunnel=FakeTunnel("https://a.trycloudflare.com"),
                  browse=lambda u: opened.append(u) or True).join(5)
    assert opened == ["https://a.trycloudflare.com"] and panel.local == 0


def test_without_a_tunnel_the_local_panel_opens():
    panel, opened = LocalPanel(), []
    open_on_start(panel, env={}, delay=0, tunnel=FakeTunnel(None), browse=opened.append).join(5)
    assert opened == [] and panel.local == 1
