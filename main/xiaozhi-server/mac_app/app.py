"""Menu-bar app: `python -m mac_app`."""
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from mac_app.ble_central import BleService, ensure_bluetooth_usage
from mac_app import phone_pair
from mac_app.config import SERVER_DIR, load


def cu_dir():
    return Path(os.environ.get("VOICE_BOX_DATA", Path.home() / "esp/voice-note-box/data")) / "computer_use"


def cu_session_on(idle=1800):
    """True while a computer use session is on (the voice server's plugin keeps its timestamp fresh)."""
    try:
        return time.time() - json.loads((cu_dir() / "session.json").read_text())["ts"] < idle
    except (OSError, ValueError, KeyError, TypeError):
        return False


def cu_running(max_age=600):
    """A computer-use run is active: its state file (data/computer_use/state.json) exists and is recent."""
    f = Path(os.environ.get("VOICE_BOX_DATA", Path.home() / "esp/voice-note-box/data")) / "computer_use" / "state.json"
    try:
        return time.time() - f.stat().st_mtime < max_age
    except OSError:
        return False

from mac_app.controller import Controller

__all__ = ["Controller", "main"]

ICONS = {"idle": "vb", "connecting": "vb…", "listening": "vb●", "thinking": "vb…", "speaking": "vb♪", "muted": "vb⊘", "stealth": "vb◌", "error": "vb!", "offline": "X"}
LABEL = "com.voicebox.macapp"
PLIST = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
TEMPLATE = Path(__file__).with_name("com.voicebox.macapp.plist.template")


PUSH_DIR = None  # the data folder holding ntfy_topic; set in main()


def mac_locked() -> bool:
    try:
        out = subprocess.run(["/usr/sbin/ioreg", "-n", "Root", "-d1"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return re.search(r'"IOConsoleLocked"\s*=\s*Yes', out) is not None


def notify(text: str, title: str = "vibi", sound: str = ""):
    """No Mac notification. With the Mac locked the text goes to the phone through ntfy.sh (topic in data/ntfy_topic)."""
    if PUSH_DIR is None or not mac_locked():
        return
    try:
        import urllib.request

        topic = (Path(PUSH_DIR) / "ntfy_topic").read_text().strip()
        if topic:
            req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=text[:180].encode("utf-8"),
                                         headers={"Title": title, "Priority": "high"})
            urllib.request.urlopen(req, timeout=10).close()
    except Exception as e:
        print(f"[notify] phone push failed: {e}", flush=True)


def notification_clicked(panel, data_dir):
    """Open Vibi Ctrl Chat. Each click is noted in data/notify_click.log: the app's own output is not kept."""
    try:
        panel.open("chat")
        result = "opened Vibi Ctrl"
    except Exception as e:
        result = f"failed: {type(e).__name__}: {e}"
    try:
        with open(Path(data_dir) / "notify_click.log", "a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} clicked, {result}\n")
    except (OSError, TypeError):
        pass


def login_item_enabled() -> bool:
    return PLIST.exists()


def set_login_item(enabled: bool):
    domain = f"gui/{os.getuid()}"
    if enabled:
        PLIST.parent.mkdir(parents=True, exist_ok=True)
        PLIST.write_text(TEMPLATE.read_text().replace("{python}", sys.executable).replace("{workdir}", str(SERVER_DIR)))
        subprocess.run(["launchctl", "bootstrap", domain, str(PLIST)], check=False)
    else:
        subprocess.run(["launchctl", "bootout", f"{domain}/{LABEL}"], check=False)
        PLIST.unlink(missing_ok=True)


def build_controller():
    from mac_app.audio import Mic, SaySpeaker, Speaker
    from mac_app.session import Session
    from mac_app.wake import WakeDetector, whisper_transcriber

    cfg = load()
    speaker = Speaker(cfg.speaker_rate) if os.environ.get("MAC_APP_VOICE") == "edge" else SaySpeaker(os.environ.get("MAC_APP_VOICE", ""))
    transcribe = whisper_transcriber()
    if os.environ.get("MAC_APP_DEBUG"):
        def transcribe(audio, _t=transcribe):  # noqa: F811
            text = _t(audio)
            print(f"[wake] heard: {text!r} peak={abs(audio).max():.3f}", flush=True)
            return text
    detector = WakeDetector(transcribe, cfg.wake_phrase)
    return Controller(
        cfg, speaker, detector, lambda cb: Mic(cb),
        lambda q, on_state: Session(cfg.server_url, q, speaker, idle_timeout=cfg.idle_timeout, on_state=lambda st: (print(f"[session] {st}", flush=True), on_state(st))[1]
                                    if os.environ.get("MAC_APP_DEBUG") else on_state(st)), notify)


def open_iphone_mirroring(run=None):
    """Menu: open the macOS iPhone Mirroring app so the user can unlock the phone. Vibi then drives it for "on my iPhone ..." requests
    (it never types a passcode). Returns True when the app was asked to open."""
    run = run or subprocess.run
    try:
        return run(["open", "-a", "iPhone Mirroring"], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def install_dock_menu(ctl, menu_app):
    """Right-click the Dock icon: "Disable tones" with a checkmark, kept in step with the menu-bar item."""
    import objc
    from AppKit import NSMenu, NSMenuItem
    from rumps import rumps as _r

    delegate = _r.NSApp

    class _Toggle(objc.lookUpClass("NSObject")):
        def toggle_(self, sender):
            on = not ctl.tones_disabled()
            ctl.set_tones_disabled(on)
            menu_app.tones.state = on

    toggler = _Toggle.alloc().init()

    def applicationDockMenu_(self, app):
        menu = NSMenu.alloc().init()
        item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Disable tones", "toggle:", "")
        item.setTarget_(toggler)
        item.setState_(1 if ctl.tones_disabled() else 0)
        menu.addItem_(item)
        return menu

    objc.classAddMethods(delegate, [objc.selector(applicationDockMenu_, signature=b"@@:@")])
    install_dock_menu._keep = toggler


def main():
    import faulthandler

    import rumps

    faulthandler.enable()  # native crashes (PortAudio, Opus) leave a traceback in data/mac_app.log

    from mac_app.overlay import Overlay

    ctl = build_controller()
    ensure_bluetooth_usage()
    ble = BleService(ctl.cfg)
    ble.start()
    from mac_app.collector import BoardService, CollectorService, ReaderService
    collector = CollectorService()
    collector.start()
    board = BoardService()
    board.start()
    ReaderService().start()
    from mac_app.chart_overlay import ChartOverlay
    chart = ChartOverlay(ctl.cfg.data_dir)
    reader_card = ChartOverlay(ctl.cfg.data_dir, reader=True)
    from mac_app.ctrl import CtrlPanel, open_on_start, register_hotkeys
    from mac_app.ctrl_tunnel import HEALTH_EVERY, Tunnel, start_on_launch

    panel = CtrlPanel(ctl.cfg.data_dir, SERVER_DIR, lambda text: ctl.start_session(text, force=True),
                      quit_app=lambda: rumps.quit_application(), set_muted=lambda on: ctl.set_muted(on), set_stealth=lambda on: ctl.set_stealth(on))
    tunnel = Tunnel(panel, ctl.cfg.data_dir)
    from mac_app import ctrl_app
    try:  # 127.0.0.1 only; the Reader overlay talks to it, the tunnel (when on) serves it. The port a kept tunnel uses:
        saved = int(json.loads((ctl.cfg.data_dir / "ctrl_tunnel_proc.json").read_text()).get("port") or 0)
    except (OSError, ValueError, TypeError, AttributeError):
        saved = 0
    for port in dict.fromkeys((saved, 0)):
        try:
            panel.start_remote(port)
            break
        except OSError as e:
            print(f"[ctrl] remote listener on {port}: {e}", flush=True)
    ctrl_app.PairServer(panel.pairing).start()  # Wi-Fi: only the sealed remote address for a paired app
    from mac_app import ctrl_tickers
    ctrl_tickers.start_watcher(ctl.cfg.data_dir)  # price alerts must run from launch, not only after Vibi Ctrl is first opened
    global PUSH_DIR
    PUSH_DIR = ctl.cfg.data_dir
    rumps.notifications(lambda _: notification_clicked(panel, ctl.cfg.data_dir))
    overlay = Overlay(lambda: 0.3 if ctl.mirroring else ctl._speaker.level(), lambda: 0.05 if ctl.mirroring else ctl.mic_level)

    class MenuApp(rumps.App):
        def __init__(self):
            super().__init__("vibi", title=ICONS["idle"], quit_button=None)
            self.status = rumps.MenuItem("Say “Hi bibi”")
            self.modes = {m: rumps.MenuItem(t, callback=self.on_mode) for m, t in
                          (("active", "Active (listen and speak)"), ("stealth", "Stealth (animation and typed chat only)"),
                           ("mute", "Mute (board and Mac)"))}
            self.mode_menu = rumps.MenuItem("Listen mode")
            for it in self.modes.values():
                self.mode_menu.add(it)
            self._show_mode(ctl.listen_mode())
            self.retry = rumps.MenuItem("Retry microphone", callback=lambda _: ctl.retry_mic())
            self.login = rumps.MenuItem("Start at Login", callback=self.on_login)
            self.login.state = login_item_enabled()
            self.devices = {m: rumps.MenuItem(t, callback=self.on_device) for m, t in
                            (("auto", "Auto (board when connected)"), ("mac", "This Mac"), ("board", "Board"))}
            self.device_menu = rumps.MenuItem("Audio device")
            for it in self.devices.values():
                self.device_menu.add(it)
            self._show_device(ctl.device_mode())
            self.links = {m: rumps.MenuItem(t, callback=self.on_link) for m, t in
                          (("auto", "Auto (Wi-Fi, Bluetooth if needed)"), ("bluetooth", "Bluetooth"))}
            self.link_menu = rumps.MenuItem("Board link")
            for it in self.links.values():
                self.link_menu.add(it)
            self._show_link(ctl.board_link())
            self.auto = rumps.MenuItem("Speak updates on their own", callback=self.on_auto)
            self.auto.state = ctl.auto_speak()
            self.tones = rumps.MenuItem("Disable tones", callback=self.on_tones)
            self.tones.state = ctl.tones_disabled()
            self.animation = rumps.MenuItem("Voice animation", callback=self.on_animation)
            self.animation.state = ctl.voice_animation_enabled()
            self.ctrl = rumps.MenuItem("Vibi Ctrl")  # same tabs as the Vibi Ctrl panel; each opens it on that tab
            self.ctrl.add(rumps.MenuItem("Open  (⌃I or ⌃⌥I)", callback=lambda _: panel.open()))
            self.ctrl.add(None)
            for key, name in (("chat", "Chat"), ("notes", "Notes"), ("components", "Status")):
                self.ctrl.add(rumps.MenuItem(name, callback=lambda _, k=key: panel.open(k)))
            self.chart = rumps.MenuItem("Chart overlay", callback=self.on_chart)
            self.reader_card = rumps.MenuItem("Reader overlay", callback=self.on_reader_card)
            self.app_menu = rumps.MenuItem("Vibi iPhone app")
            self.app_menu.add(rumps.MenuItem("Pair iPhone…", callback=self.on_pair_app))
            self.app_menu.add(rumps.MenuItem("Unpair all", callback=self.on_unpair_app))
            self.cu_session = rumps.MenuItem("Computer use session", callback=self.on_cu_session)
            self.iphone = rumps.MenuItem("iPhone Mirroring (unlock, then say “on my iPhone …”)", callback=lambda _: open_iphone_mirroring())
            self.remote = rumps.MenuItem("Remote tunnel: off (click to start)", callback=self.on_remote)
            self.remote_copy = rumps.MenuItem("Copy remote link", callback=self.on_copy_remote)
            self.menu = [self.status, self.ctrl, self.chart, self.reader_card, self.app_menu, self.cu_session, self.iphone, self.remote, self.remote_copy, self.mode_menu, self.device_menu, self.link_menu, self.auto, self.animation, self.tones, self.retry, self.login, None, rumps.MenuItem("Quit", callback=self.on_quit)]
            self.timer = rumps.Timer(self.refresh, 0.05)
            self.timer.start()

        def refresh(self, _):
            s = ctl.display_state()
            self.title = ICONS.get(s, ICONS["idle"])
            if time.monotonic() >= getattr(self, "_relay_at", 0.0):
                self._relay_at = time.monotonic() + 1.0
                ctl.relay_notifications(notify)
            tunnel.poll_cmd()
            on = cu_session_on()
            title = "Computer use session: on (click to end)" if on else "Computer use session (click to start)"
            if self.cu_session.title != title:
                self.cu_session.title = title
            self.cu_session.state = on
            self.chart.state = chart.running()  # the card also has its own close button
            self.reader_card.state = reader_card.running()
            self._show_remote()
            self._show_mode(ctl.listen_mode())  # follows a mode set from Vibi Ctrl or the CLI
            try:
                busy = s == "idle" and cu_running()  # a computer-use run is working in the background
                overlay.update(("working" if busy else s) if ctl.voice_animation_enabled() else "idle")  # "idle": hidden when disabled
            except Exception as e:  # never let the overlay break the menu bar
                print(f"[overlay] {e}", flush=True)
            self.status.title = ctl.error if ctl.error else ("Board offline: no heartbeat for 5 min" if s == "offline" else "Stealth: type commands in Vibi Ctrl" if s == "stealth" else f"State: {s}" if s != "idle" else "Say “Hi bibi”")

        def _show_remote(self):
            on = tunnel.running()
            title = ("Remote tunnel: starting…" if not tunnel.url else f"Remote tunnel: on, {tunnel.url.split('//', 1)[-1]} (click to stop)") if on else "Remote tunnel: off (click to start)"
            if self.remote.title != title:
                self.remote.title = title
            self.remote.state = on
            if (self.remote_copy.callback is not None) != (on and bool(tunnel.url)):  # enabled only while a URL exists
                self.remote_copy.set_callback(self.on_copy_remote if on and tunnel.url else None)

        def on_chart(self, item):
            problem = chart.toggle()
            item.state = chart.running()
            if problem:
                rumps.alert("Chart overlay", problem)

        def on_reader_card(self, item):
            problem = reader_card.toggle()
            item.state = reader_card.running()
            if problem:
                rumps.alert("Reader overlay", problem)

        def on_pair_app(self, _):
            if not (tunnel.running() and tunnel.url):
                rumps.alert("Pair iPhone", "Start the remote tunnel first: pairing goes through it (https), never over the Wi-Fi.")
                return
            def go():  # devicectl can take a minute: off the menu's thread, answered by a notification
                problem = phone_pair.send(tunnel.url, panel.pairing.new_code)
                if problem is None:
                    return notify("The Vibi app on your iPhone was restarted with a fresh pairing link.", "Pair iPhone")
                subprocess.run(["pbcopy"], input=tunnel.pair_link().encode())  # may hold the login token: clipboard only, never logged
                notify(f"{problem}. The pairing link is on the clipboard instead: open it in Safari on the iPhone.", "Pair iPhone")

            threading.Thread(target=go, daemon=True).start()

        def on_unpair_app(self, _):
            if rumps.alert("Unpair all", "Every paired Vibi iPhone app loses access until it is paired again.", ok="Unpair", cancel="Cancel") == 1:
                ctrl_app.rotate(ctl.cfg.data_dir)

        def on_cu_session(self, item):
            """Click: start a computer use session (every request is a task on the Mac) and open the chat on it; click again to end."""
            f = cu_dir() / "session.json"
            if cu_session_on():
                f.unlink(missing_ok=True)
                return
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps({"ts": time.time()}))
            panel.open("chat", to="computer")

        def on_copy_remote(self, _):
            link = tunnel.link()
            if link:
                subprocess.run(["pbcopy"], input=link.encode())  # may hold the login token: clipboard only, never logged

        def _show_device(self, mode):
            for m, it in self.devices.items():
                it.state = m == mode

        def on_device(self, item):
            mode = next(m for m, it in self.devices.items() if it is item)
            ctl.set_device_mode(mode)
            self._show_device(mode)

        def _show_link(self, mode):
            for m, it in self.links.items():
                it.state = m == mode

        def on_link(self, item):
            mode = next(m for m, it in self.links.items() if it is item)
            ctl.set_board_link(mode)
            self._show_link(mode)

        def on_auto(self, item):
            item.state = not item.state
            ctl.set_auto_speak(bool(item.state))

        def on_tones(self, item):
            item.state = not item.state
            ctl.set_tones_disabled(bool(item.state))

        def on_animation(self, item):
            item.state = not item.state
            ctl.set_voice_animation(bool(item.state))

        def _show_mode(self, mode):
            for m, it in self.modes.items():
                it.state = m == mode

        def on_mode(self, item):
            mode = next(m for m, it in self.modes.items() if it is item)
            ctl.set_listen_mode(mode)
            self._show_mode(mode)

        def on_remote(self, item):
            if tunnel.running():
                tunnel.stop()
                return
            if not tunnel.start():
                rumps.alert("Remote access", tunnel.error)
                return
            threading.Thread(target=self._announce_remote, daemon=True).start()

        def _announce_remote(self):
            for _ in range(60):
                if tunnel.url:
                    subprocess.run(["pbcopy"], input=tunnel.link().encode())  # login link goes to the clipboard, not the log
                    print(f"[ctrl] remote access on: {tunnel.url} (login link copied to clipboard)", flush=True)
                    return
                time.sleep(0.5)

        def on_login(self, item):
            item.state = not item.state
            set_login_item(bool(item.state))

        def on_quit(self, _):
            tunnel.stop()  # Quit ends remote access; a restart keeps it
            ble.stop()
            collector.stop()
            board.stop()
            ctl.stop()
            rumps.quit_application()

    ctl.start()
    from mac_app import cu_agent
    cu_agent.start(ctl.cfg.data_dir)
    armed = register_hotkeys(panel.open)
    print(f"[ctrl] hotkeys: {armed}", flush=True)
    try:  # the log can be hard to find: leave the result where the panel/support can read it
        (ctl.cfg.data_dir / "ctrl_hotkeys.json").write_text(json.dumps({"pid": os.getpid(), "armed": armed}))
    except OSError:
        pass
    app = MenuApp()
    install_dock_menu(ctl, app)
    start_on_launch(tunnel, lambda link: subprocess.run(["pbcopy"], input=link.encode()))
    threading.Thread(target=phone_pair.follow, args=(lambda: tunnel.url, panel.pairing.new_code, tunnel.kept),
                     kwargs={"ask": ctl.cfg.data_dir / "pair_phone.cmd", "slow": HEALTH_EVERY,
                             "app_host": lambda: ctrl_app.last_host(ctl.cfg.data_dir)}, daemon=True).start()
    open_on_start(panel, tunnel=tunnel)
    app.run()
