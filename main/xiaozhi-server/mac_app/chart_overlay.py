"""The chart overlay: voice-note-box's Rust card (chart-overlay/) that floats the Reader's chart over everything.

Started and stopped from the Vibi menu. It pulls its data from the Reader on 127.0.0.1:8767, which Vibi already runs,
and quits by itself when Vibi is gone."""
import atexit
import subprocess

from mac_app.collector import VOICE_BOX

BINARY = VOICE_BOX / "chart-overlay" / "target" / "release" / "vibi-chart-overlay"


class ChartOverlay:
    def __init__(self, data_dir, binary=BINARY, popen=subprocess.Popen, reader=False):
        """reader=True: the same program's Reader overlay (message board, inbox, reader, books, playlist), which talks to
        Vibi Ctrl's 127.0.0.1 remote listener with the Vibi app key (mac_app/ctrl_app.py)."""
        self.state = data_dir / ("reader_overlay.json" if reader else "chart_overlay.json")
        self.extra = ["--reader", "--data", str(data_dir)] if reader else []
        self.binary, self._popen, self._proc = binary, popen, None
        atexit.register(self.stop)

    def running(self):
        return self._proc is not None and self._proc.poll() is None

    def toggle(self):
        """Show or hide the card. Returns why it could not be shown, or ""."""
        if self.running():
            self.stop()
            return ""
        if not self.binary.is_file():
            return f"The overlay isn't built yet. In Terminal: cd {self.binary.parents[2]} && cargo build --release"
        try:
            self._proc = self._popen([str(self.binary), "--state", str(self.state), *self.extra])
        except OSError as e:
            return f"The overlay could not start: {e}"
        return ""

    def stop(self):
        if self.running():
            self._proc.terminate()
            try:
                self._proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        self._proc = None
