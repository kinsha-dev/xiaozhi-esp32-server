from pathlib import Path

HTML = (Path(__file__).resolve().parents[1] / "ctrl_ui" / "index.html").read_text()


def test_dropping_a_file_attaches_it_and_dropped_text_goes_in_the_box():
    assert 'document.addEventListener("drop"' in HTML
    assert "f.forEach(attachFile)" in HTML and "insertText(t)" in HTML
    assert 'document.addEventListener("dragover"' in HTML and "e.preventDefault()" in HTML


def test_dragging_only_counts_on_the_chat_tab_and_shows_a_drop_hint():
    assert 'tab=="chat"&&[...(e.dataTransfer?.types||[])]' in HTML
    assert "body.dropping::after" in HTML and "Drop to attach" in HTML


def test_a_reply_box_takes_pasted_and_dropped_files_too():
    # pasting in the inline reply box is no longer skipped, and the reply carries the attachments
    assert 'e.target.closest?.(".replybox"))return' not in HTML
    assert '{id:"files",component:"Text",variant:"caption",text:{"@path":"/reply/fileName"}}' in HTML
    assert "...(t.thread_id?{thread_id:t.thread_id}:{}),...files}" in HTML
    assert "Files can't be added to a todo" in HTML and 'A2ui.set(rs,"/reply/fileName"' in HTML
