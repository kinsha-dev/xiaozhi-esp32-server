from pathlib import Path

HTML = (Path(__file__).resolve().parents[1] / "ctrl_ui" / "index.html").read_text()


def test_every_reply_button_has_a_copy_button_next_to_it():
    assert "el.append(Reply.button(rt),Reply.copy(rt))" in HTML
    assert "navigator.clipboard.writeText" in HTML and 'execCommand("copy")' in HTML
