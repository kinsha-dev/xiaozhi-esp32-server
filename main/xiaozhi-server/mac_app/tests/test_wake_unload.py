from mac_app import wake
from mac_app.controller import Controller


def test_unload_drops_the_model():
    wake._model = object()
    wake.unload()
    assert wake._model is None
    wake.unload()  # nothing loaded: fine


def test_stealth_and_mute_unload_the_wake_model(monkeypatch):
    calls = []
    monkeypatch.setattr(wake, "unload", lambda: calls.append(1))

    class Mic:
        def start(self): pass
        def stop(self): pass

    ctl = Controller.__new__(Controller)
    ctl.stealth = ctl.muted = False
    ctl._mic = Mic()
    ctl.device_mode = lambda: "mac"
    ctl._stealth_file = ctl._mute_file = lambda: None
    ctl._skip_backlog = lambda: None
    ctl.set_stealth(True)
    ctl.set_stealth(False)
    ctl.set_muted(True)
    ctl.set_muted(False)
    assert len(calls) == 2
