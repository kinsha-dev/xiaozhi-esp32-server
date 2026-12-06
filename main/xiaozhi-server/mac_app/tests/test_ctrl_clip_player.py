from pathlib import Path

HTML = (Path(__file__).resolve().parents[1] / "ctrl_ui" / "index.html").read_text()


def test_clip_links_play_inline_with_the_still_as_poster_and_keep_the_downloads():
    assert 'document.createElement("video")' in HTML and 'className="clipvid"' in HTML
    assert 'v.controls=true' in HTML and 'replace("/clip-","/still-")' in HTML
    assert "wrap.append(bar);return wrap" in HTML and "All clips (zip)" in HTML
