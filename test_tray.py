"""Exercise notifications without touching the real tray or user's data."""

from pathlib import Path
import threading
import tempfile
import unittest
from unittest.mock import Mock, patch

from monitor import tray


def row(status, stamp=100, tid="private", **values):
    return dict(
        {
            "root": "store",
            "id": tid,
            "name": "secret",
            "archived": False,
            "status": status,
            "client": "CLI",
            "events": [(stamp, "event")],
            "retry": [],
            "failed": None,
        },
        **values
    )


class ChangesTests(unittest.TestCase):
    def setUp(self):
        self.changes = tray.Changes()

    def update(self, now, *rows):
        return self.changes.update({"rows": rows, "now": now})

    def test_baseline_archive_and_completion(self):
        self.assertEqual(self.update(100, row("done"))[2], "")
        self.assertEqual(self.update(105, row("busy", 104))[0], "running")
        self.assertEqual(self.update(110, row("done", 109))[2], "CLI · 本轮完成")
        self.assertEqual(self.update(115, row("done", 109))[2], "")
        self.assertEqual(
            self.update(120, row("done", 119, archived=True)),
            ("idle", "进行中 0 · 需关注 0", ""),
        )
        self.assertEqual(self.update(125, row("done", 119))[2], "")

    def test_short_turns_and_new_sessions(self):
        self.update(100, row("done", 80))
        self.assertEqual(
            self.update(105, row("done", 102), row("done", 103, "other"))[2],
            "CLI · 本轮完成 × 2",
        )
        self.assertEqual(
            self.update(110, row("stop", 108, client="App"))[2], "App · 已中断"
        )

    def test_aggregates_without_personal_data(self):
        self.update(100)
        badge, summary, message = self.update(
            105,
            row("failed", 101, client="secret"),
            row("retry", 102, "two", retry=[(103, "503")]),
            row("busy", 100, "three"),
        )
        self.assertEqual(badge, "failed")
        self.assertEqual(summary, "进行中 2 · 需关注 2")
        self.assertEqual(message, "其他 · 请求异常\nCLI · 正在重试")

    def test_retry_storm_and_cooldown(self):
        self.update(100, row("busy"))
        self.assertEqual(
            self.update(105, row("retry", retry=[(103, "502")]))[2], "CLI · 正在重试"
        )
        self.assertEqual(self.update(110, row("retry", retry=[(107, "502")]))[2], "")
        self.update(115, row("busy"))
        self.assertEqual(self.update(120, row("retry", retry=[(119, "502")]))[2], "")
        self.update(230, row("busy"))
        self.assertEqual(
            self.update(235, row("retry", retry=[(233, "502")]))[2], "CLI · 正在重试"
        )

    def test_quiet_transition_once(self):
        self.update(100, row("busy"))
        self.assertEqual(
            self.update(290, row("quiet")),
            ("attention", "进行中 1 · 需关注 1", "CLI · 长时间无更新"),
        )
        self.assertEqual(self.update(295, row("quiet"))[2], "")
        self.assertEqual(
            self.update(300, row("failed", failed=299))[2], "CLI · 请求异常"
        )


class DesktopTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "data" / "muted"

    def desktop(self):
        return tray.Desktop(self.path.parent, self.path, Mock(), Mock(), Mock())

    def test_preferences_across_restart(self):
        d = self.desktop()
        self.assertTrue(d.enabled)
        d.set_enabled(False)
        self.assertEqual(self.path.read_bytes(), b"")
        restarted = self.desktop()
        self.assertFalse(restarted.enabled)
        restarted.set_enabled(True)
        self.assertTrue(self.desktop().enabled)

    def test_background_without_page_or_usage_scan(self):
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                d = self.desktop()
                d.visible = True
                d.set_enabled(enabled)
                d.stop = Mock()
                d.stop.is_set.side_effect = [False, False, False, False, True]
                d.read_status.side_effect = [
                    dict(now=100, rows=[row("busy")]),
                    dict(now=105, rows=[row("done", 104)]),
                ]
                d.balloon = Mock()
                with patch.object(tray, "post", create=True), patch.object(
                    tray, "REFRESH", 1, create=True
                ):
                    d.watch()
                self.assertEqual(d.balloon.call_count, int(enabled))
                d.open_panel.assert_not_called()

    def test_double_click_only_opens_once(self):
        d = self.desktop()
        with patch.object(tray.time, "monotonic", return_value=10):
            d.open()
            d.open()
        self.assertTrue(d.opening.acquire(timeout=2))
        d.opening.release()
        d.open_panel.assert_called_once()

    def test_overlapping_tab_search_is_coalesced(self):
        d = self.desktop()
        release = threading.Event()
        d.open_panel.side_effect = lambda: release.wait(2)
        d.open()
        d.last_open = 0
        d.open()
        release.set()
        self.assertTrue(d.opening.acquire(timeout=2))
        d.opening.release()
        d.open_panel.assert_called_once()
