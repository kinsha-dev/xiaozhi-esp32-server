from pathlib import Path

HTML = (Path(__file__).resolve().parents[1] / "ctrl_ui" / "index.html").read_text()


def test_dropping_a_file_attaches_it_and_dropped_text_goes_in_the_box():
    assert 'document.addEventListener("drop"' in HTML
    assert "attachFile(f[0])" in HTML and "insertText(t)" in HTML
    assert 'document.addEventListener("dragover"' in HTML and "e.preventDefault()" in HTML


def test_dragging_only_counts_on_the_chat_tab_and_shows_a_drop_hint():
    assert 'tab=="chat"&&[...(e.dataTransfer?.types||[])]' in HTML
    assert "body.dropping::after" in HTML and "Drop to attach" in HTML
