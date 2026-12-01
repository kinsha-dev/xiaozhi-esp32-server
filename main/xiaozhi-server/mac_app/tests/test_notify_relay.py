import json
import time

from mac_app.tests.test_mute import make


def queue(tmp_path, *rows):
    with open(tmp_path / "mac_notify.jsonl", "a") as f:
        for title, text, age in rows:
            f.write(json.dumps({"ts": time.time() - age, "title": title, "text": text}) + "\n")


def test_queued_notifications_are_shown_once_newest_per_title(tmp_path):
    ctl, _ = make(tmp_path)
    queue(tmp_path, ("Voice box", "one", 0), ("Voice box", "two", 0), ("Reminder", "old", 600))
    shown = []
    ctl.relay_notifications(lambda *a: shown.append(a))
    ctl.relay_notifications(lambda *a: shown.append(a))
    assert shown == [("two", "Voice box", "")]


def test_stealth_drops_voice_box_but_keeps_reminders(tmp_path):
    ctl, _ = make(tmp_path)
    ctl.stealth = True
    queue(tmp_path, ("Voice box", "update", 0), ("Reminder", "tea", 0))
    shown = []
    ctl.relay_notifications(lambda *a: shown.append(a))
    assert shown == [("tea", "Reminder", "")]
