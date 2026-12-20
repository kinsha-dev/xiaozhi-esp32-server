import sys

from mac_app.chart_overlay import ChartOverlay


def fake_card(tmp_path):
    card = tmp_path / "chart-overlay" / "target" / "release" / "card"
    card.parent.mkdir(parents=True)
    card.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(30)\n")
    card.chmod(0o755)
    return card


def test_the_menu_item_shows_and_hides_the_card(tmp_path):
    o = ChartOverlay(tmp_path, fake_card(tmp_path))
    assert not o.running()
    assert o.toggle() == "" and o.running()
    proc = o._proc
    assert proc.args[1:] == ["--state", str(tmp_path / "chart_overlay.json")]
    assert o.toggle() == "" and not o.running() and proc.poll() is not None


def test_a_card_closed_with_its_own_button_can_be_shown_again(tmp_path):
    o = ChartOverlay(tmp_path, fake_card(tmp_path))
    o.toggle()
    o._proc.kill()
    o._proc.wait()
    assert not o.running()
    assert o.toggle() == "" and o.running()
    o.stop()


def test_a_missing_build_says_what_to_do(tmp_path):
    o = ChartOverlay(tmp_path, tmp_path / "chart-overlay" / "target" / "release" / "card")
    assert "cargo build --release" in o.toggle() and str(tmp_path / "chart-overlay") in o.toggle()
    assert not o.running()
