import io
import zipfile

from mac_app.ctrl import CtrlPanel


def panel(tmp_path):
    run = tmp_path / "clips" / "abc-1"
    run.mkdir(parents=True)
    (run / "clip-1.mp4").write_bytes(b"video")
    (run / "manifest.json").write_bytes(b"{}")
    p = CtrlPanel(tmp_path, tmp_path, lambda text: True)
    p.token = "tok"
    return p


def test_clip_is_served_by_the_panel(tmp_path):
    assert panel(tmp_path).handle("GET", "/media/clips/abc-1/clip-1.mp4", {"t": "tok"}) == (200, "video/mp4", b"video")


def test_clip_needs_the_token_and_a_clip_name(tmp_path):
    p = panel(tmp_path)
    assert p.handle("GET", "/media/clips/abc-1/clip-1.mp4", {})[0] == 403
    for path in ("clips/abc-1/manifest.json", "clips/../clip-1.mp4", "clips/abc-1/clip-2.mp4"):
        assert p.handle("GET", "/media/" + path, {"t": "tok"})[0] == 404


def test_all_clips_download_as_one_zip(tmp_path):
    p = panel(tmp_path)
    code, ctype, data = p.handle("GET", "/media/clips/abc-1/all.zip", {"t": "tok"})
    assert (code, ctype) == (200, "application/zip")
    assert zipfile.ZipFile(io.BytesIO(data)).namelist() == ["clip-1.mp4"]
    assert p.handle("GET", "/media/clips/abc-2/all.zip", {"t": "tok"})[0] == 404


def test_trailer_is_served_by_the_panel(tmp_path):
    p = panel(tmp_path)
    (tmp_path / "clips" / "abc-1" / "trailer.mp4").write_bytes(b"joined")
    assert p.handle("GET", "/media/clips/abc-1/trailer.mp4", {"t": "tok"}) == (200, "video/mp4", b"joined")


def test_meme_pictures_are_served_and_unknown_names_are_not(tmp_path):
    p = panel(tmp_path)
    (tmp_path / "memes").mkdir()
    (tmp_path / "memes" / "0123456789abcdef.jpg").write_bytes(b"img")
    assert p.handle("GET", "/media/memes/0123456789abcdef.jpg", {"t": "tok"}) == (200, "image/jpeg", b"img")
    assert p.handle("GET", "/media/memes/fedcba9876543210.jpg", {"t": "tok"})[0] == 404
    assert p.handle("GET", "/media/memes/../index.json", {"t": "tok"})[0] == 404


def test_brief_inbox_cuts_long_texts_and_only_the_last_day_is_asked_for(tmp_path, monkeypatch):
    from mac_app import ctrl_backend as cb
    asked = {}

    def fake(data_dir, limit=300, hours=48, **kw):
        asked["hours"] = hours
        return [{"id": "a1", "source": "Vibi", "channel": "videos", "direction": "to", "ts": 1, "time": "t", "status": "done",
                 "body": "Desk digest\n" + "word " * 2000, "reader": True}]
    monkeypatch.setattr(cb, "messages", fake)
    brief = cb.inbox(tmp_path, brief=True)["items"][0]
    assert brief["more"] is True and len(brief["text"]) == cb.INBOX_PREVIEW
    assert asked["hours"] == cb.INBOX_HOURS  # the list starts with the last day only
    full = cb.inbox(tmp_path, hours=0)["items"][0]
    assert "more" not in full and len(full["text"]) > 5000 and asked["hours"] == 0
