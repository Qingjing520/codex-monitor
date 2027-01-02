"""Desktop integration without opening a window or changing user settings."""
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import threading
import time
from queue import Queue
import unittest
from unittest.mock import MagicMock, patch

from monitor import desktop


class DesktopTest(unittest.TestCase):
    def line(self, *states, enabled=False, seconds=None, done=False):
        rows = [dict(last=i, status=s, name="secret", retry=[(1, "502")], archived=False)
                for i, s in enumerate(states)]
        rows.append(dict(last=100, status="failed", archived=True, retry=[(1, "503")]))
        return desktop.status_line(dict(rows=rows, gpu=(25, 4096, 8192)),
                                   dict(enabled=enabled, seconds=seconds), 12345, done)

    def test_only_aggregates(self):
        self.assertEqual(self.line("waiting", "tool", "retry", "failed"),
                         "stats retry 3 3 4 12,345 25% 4.0/8.0GB off")
        self.assertEqual(desktop.status_line({"rows": []}, {"enabled": False}, None),
                         "stats idle 0 0 0 - - - off")

    def test_terminal_states(self):
        self.assertIn(" fail ", self.line("done", "failed", done=True))
        self.assertIn(" idle ", self.line("failed", "stop", done=True))
        self.assertIn(" done ", self.line("failed", "done", done=True))
        self.assertIn(" wait ", self.line("waiting", "tool"))
        self.assertIn(" run ", self.line("failed", "tool"))

    def test_shutdown_indicator(self):
        self.assertIn(" power ", self.line("done", enabled=True))
        self.assertTrue(self.line(enabled=True, seconds=0).endswith(" 0"))
        self.assertIn(" run ", self.line("busy", enabled=True))

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.host = desktop.Host(SimpleNamespace(server_port=18790, desktop=None), root / "local",
                                 root, None, None, None, None)

    def start_metrics(self, usage):
        host = self.host
        host.mini = True
        host.usage = usage
        host.server.power = MagicMock()
        host.server.power.status.return_value = {"enabled": True}
        host.child = MagicMock()
        host.child.poll.return_value = None
        host.snapshot = lambda: {"rows": [dict(status="busy", archived=False, retry=[], last=10)]}
        lines = Queue()
        host.send = lambda line: lines.put(line) or True
        worker = threading.Thread(target=host.metrics, args=(host.child,), daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(host.wake.set)
        self.addCleanup(host.stop.set)
        return lines

    def test_late_http_scan_cannot_undo_a_faster_tray_scan(self):
        newer = {"scanNumber": 4, "reviewRevision": 1, "rows": []}
        self.host.update(newer)
        self.host.wake.clear()
        self.host.update(dict(newer, scanNumber=3))
        self.assertIs(self.host.latest, newer)
        self.assertFalse(self.host.wake.is_set())

    def test_late_snapshot_cannot_restore_a_reviewed_incident(self):
        current = {"reviewRevision": 2, "rows": []}
        self.host.update(current)
        self.host.wake.clear()
        self.host.update({"reviewRevision": 1, "rows": []})
        self.assertIs(self.host.latest, current)
        self.assertFalse(self.host.wake.is_set())

    def test_slow_usage_does_not_block_task_and_power_changes(self):
        release, started = threading.Event(), threading.Event()

        def scan():
            started.set()
            release.wait(5)
            return 42

        lines = self.start_metrics(scan)
        self.addCleanup(release.set)
        self.assertTrue(started.wait(2))
        self.assertEqual(lines.get(timeout=2), "stats run 1 0 0 - - - on")
        self.host.server.power.status.return_value = {"enabled": False}
        self.host.update(dict(now=time.time(), rows=[dict(status="failed", archived=False, retry=[], last=11)]))
        self.assertEqual(lines.get(timeout=2), "stats fail 0 1 0 - - - off")
        release.set()
        self.assertEqual(lines.get(timeout=2), "stats fail 0 1 0 42 - - off")

    def test_usage_error_preserves_valid_summary(self):
        failed = threading.Event()

        def scan():
            failed.set()
            raise OSError("token read failed")

        lines = self.start_metrics(scan)
        self.assertTrue(failed.wait(2))
        self.assertEqual(lines.get(timeout=2), "stats run 1 0 0 - - - on")
        self.host.server.power.status.return_value = {"enabled": True, "seconds": 12}
        self.host.wake.set()
        self.assertEqual(lines.get(timeout=2), "stats run 1 0 0 - - - 12")

    def test_flags_and_fallback(self):
        host = self.host
        self.assertFalse(host.open())
        host.flag(host.browser_flag, True)
        host.flag(host.hidden_flag, True)
        self.assertTrue(host.browser_flag.exists())
        host.flag(host.browser_flag, False)
        self.assertFalse(host.browser_flag.exists())
        self.assertTrue(host.hidden_flag.exists())
        host.close()
        self.assertFalse(host.open("mini"))

    def test_pin_reports_follow_window_and_ignore_stale_hosts(self):
        from io import StringIO
        self.assertTrue(self.host.mini_pinned)
        for value in (False, True, False):
            line = "mini-pin-on" if value else "mini-pin-off"
            child = SimpleNamespace(stdout=StringIO(line + "\n"))
            self.host.child = child
            self.host.listen(child)
            self.assertEqual(self.host.mini_pinned, value)
        self.host.listen(SimpleNamespace(stdout=StringIO("mini-pin-on\n")))
        self.assertFalse(self.host.mini_pinned)

    def test_banners_are_single_pipe_messages(self):
        import base64
        text = "CLI · 本轮完成\nApp · 正在重试"
        with patch.object(self.host, "open", return_value=True) as send:
            self.assertTrue(self.host.notice(text))
            command, kind, payload = send.call_args.args[0].split()
            self.assertEqual((command, kind), ("notice", "event"))
            self.assertEqual(base64.b64decode(payload).decode(), text)

    def test_opt_in_only(self):
        registry = MagicMock()
        registry.QueryValueEx.side_effect = FileNotFoundError()
        with patch.dict(sys.modules, winreg=registry), patch.object(sys, "frozen", True, create=True):
            self.assertFalse(self.host.autostart())
            registry.SetValueEx.assert_not_called()
            self.host.autostart(True)
            command = registry.SetValueEx.call_args.args[-1]
            self.assertIn("--port 18790 --silent", command)
            self.assertNotIn("ticket", command)
            registry.QueryValueEx.side_effect = None
            registry.QueryValueEx.return_value = ("different installation", 1)
            self.host.autostart(False)
            registry.DeleteValue.assert_not_called()
