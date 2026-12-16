import os
import socket
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from mac_app import cu_agent


class FreefallAgentTests(unittest.TestCase):
    def test_only_safe_runs(self):
        ok = cu_agent._freefall_ok
        self.assertTrue(ok(["run", "--provider", "x:y", "--text", "hi"], {}))
        self.assertTrue(ok(["run"], {"FREEFALL_OPENAI_COMPATIBLE_BASE_URL": "http://127.0.0.1:11500/v1"}))
        self.assertFalse(ok(["run", "--no-confirm"], {}))
        self.assertFalse(ok(["serve"], {}))
        self.assertFalse(ok(["run"], {"FREEFALL_OPENAI_COMPATIBLE_BASE_URL": "http://evil.example/v1"}))
        self.assertFalse(ok(["run"], {"ANTHROPIC_API_KEY": "x"}))
        self.assertFalse(ok("run", {}))

    def _fake(self, body):
        d = Path(tempfile.mkdtemp())
        exe = d / "freefall"
        exe.write_text("#!/bin/sh\n" + body)
        exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
        return exe

    def test_runs_and_returns_output(self):
        exe = self._fake('echo "[ 1.0] result: done after 1 turn(s)"\n')
        a, b = socket.socketpair()
        with mock.patch.object(cu_agent, "FREEFALL", exe):
            r = cu_agent.run_freefall(a, {"freefall": ["run", "--text", "x"], "env": {}})
        self.assertEqual(r["rc"], 0)
        self.assertIn("result: done", r["out"])

    def test_client_leaving_stops_it(self):
        exe = self._fake("sleep 30\n")
        a, b = socket.socketpair()
        b.close()
        t0 = time.time()
        with mock.patch.object(cu_agent, "FREEFALL", exe):
            r = cu_agent.run_freefall(a, {"freefall": ["run"], "env": {}})
        self.assertLess(time.time() - t0, 10)
        self.assertNotEqual(r["rc"], 0)


if __name__ == "__main__":
    unittest.main()
