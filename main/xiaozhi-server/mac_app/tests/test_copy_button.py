from pathlib import Path

HTML = (Path(__file__).resolve().parents[1] / "ctrl_ui" / "index.html").read_text()


def test_every_reply_button_has_a_copy_button_next_to_it():
    assert "acts.append(Reply.button(rt),Reply.copy(rt))" in HTML
    assert "navigator.clipboard.writeText" in HTML and 'execCommand("copy")' in HTML


def test_reply_copy_and_pin_share_one_row():
    assert "acts.append(Reply.button(rt),Reply.copy(rt))" in HTML
    assert "acts.append(pinButton(rk,el))" in HTML and ".racts{display:flex" in HTML


def test_unread_dot_clears_when_the_pointer_passes_over_the_message():
    assert 'el.classList.add("unread")' in HTML and 'addEventListener("mouseenter",read' in HTML
    assert ".bub.unread::after" in HTML


def test_pinned_messages_are_highlighted_and_remembered():
    assert ".bub.pinned" in HTML and 'this.write("vctrlPins"' in HTML
    assert "b.rowKey=String(r.id)" in HTML


def test_only_one_message_is_pinned_and_it_stays_on_top():
    assert "pin(k){this.pins=this.pins.has(k)?new Set():new Set([k])" in HTML
    assert "order:-1;position:sticky" in HTML
