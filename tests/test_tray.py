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

    def test_confirmed_incident_is_not_counted_but_work_continues(self):
        from monitor import desktop
        key = "store/private"
        for state, stamp, active, extra in (
            ("failed", "100", 0, {}),
            ("quiet", "100", 1, {}),
            ("waiting", "101.5", 1, {"pendingSince": 101.5}),
            ("retry", "50", 1, {"retry": [(30, "x"), (50, "y"), (230, "x")]}),
        ):
            item = row(state, started=45.0, last=300, **extra)
            raw = {"rows": [item], "now": 300}
            marker = f"{state}/45/{stamp}"
            for ack, count in (({}, 1), ({key: marker}, 0), ({}, 1)):
                view = tray.for_display(raw, ack)
                self.assertEqual(view["rows"][0]["attentionMarker"], marker)
                badge, summary, _ = self.changes.update(view)
                self.assertEqual(summary, f"进行中 {active} · 需关注 {count}")
                line = desktop.status_line(view, {"enabled": False}, 0).split()
                self.assertEqual(line[2:4], [str(active), str(count)])
                if state == "failed" and count == 0:
                    self.assertEqual((badge, line[1]), ("idle", "idle"))
            self.assertNotIn("acknowledged", item)

    def test_new_retry_and_different_store_reopen_attention(self):
        item = row("retry", retry=[(50, "x"), (231, "x")], last=231)
        raw = {"rows": [item, dict(item, root="another")]}
        view = tray.for_display(raw, {"store/private": "retry/0/50"})
        self.assertFalse(any(r["acknowledged"] for r in view["rows"]))
        view = tray.for_display(raw, {"store/private": "retry/0/231"})
        self.assertEqual([r["acknowledged"] for r in view["rows"]], [True, False])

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
                d.wake = Mock()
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

    def test_tray_pin_and_visibility_are_independent(self):
        from types import SimpleNamespace
        d = self.desktop()
        d.shell = Mock()
        menu = Mock()
        popup = Mock(return_value=9)
        point = Mock(return_value=SimpleNamespace(x=0, y=0))
        with patch.multiple(tray, create=True, create_menu=Mock(return_value=1),
                            w=SimpleNamespace(POINT=point), user=Mock(), append=menu,
                            foreground=Mock(), popup=popup, post=Mock(), destroy_menu=Mock()), \
             patch.object(tray, "ctypes", SimpleNamespace(byref=lambda p: p), create=True):
            for pinned in (False, True):
                d.shell.mini_pinned = pinned
                d.shell.mini = not pinned
                menu.reset_mock()
                d.menu()
                menu.assert_any_call(1, 8 if pinned else 0, 9, "悬浮窗置顶")
                menu.assert_any_call(1, 0 if pinned else 8, 6, "迷你悬浮窗")
                d.shell.open.assert_called_with("mini-pin")
            popup.return_value = 6
            d.menu()
            d.shell.open.assert_called_with("mini")
        d.open_panel.assert_not_called()

    def test_banner_only_when_selected_and_test_does_not_unmute(self):
        d = self.desktop()
        d.shell = Mock()
        d.balloon = Mock()
        d.task_notice("summary")
        d.balloon.assert_called_once_with("Codex Monitor", "summary")
        d.use_banner = True
        d.task_notice("summary")
        d.shell.notice.assert_called_once_with("summary")
        d.set_enabled(False)
        d.test_notification()
        self.assertIn("后台通知当前已关闭", d.shell.notice.call_args.args[0])
        self.assertTrue(d.shell.notice.call_args.kwargs["test"])
        self.assertFalse(d.enabled)
        self.assertFalse(self.desktop().enabled)
        d.shell.notice.return_value = False
        d.task_notice("fallback")
        d.balloon.assert_called_with("Codex Monitor", "fallback")

    @unittest.skipUnless(hasattr(tray, "CALLBACK"), "Windows tray")
    def test_test_notification_reports_shell_result_without_hanging(self):
        d = self.desktop()
        d.shell = Mock()
        d.stop = Mock()
        d.stop.wait.return_value = d.stop.is_set.return_value = False
        for accepted, codes, label in [
            (False, [], "未接受"),
            (True, [], "尚无显示回执"),
            (True, [tray.NIN_BALLOONSHOW], "返回显示回执"),
            (True, [tray.NIN_BALLOONSHOW, tray.NIN_BALLOONTIMEOUT], "很快消失"),
            (True, [tray.NIN_BALLOONHIDE], "很快消失"),
        ]:
            def fake(*args):
                for code in codes:
                    d.procedure(0, tray.CALLBACK, 1, code)
                return accepted
            d.balloon = fake
            d.test_notification()
            self.assertIsNone(d.testing)
            self.assertIn(label, d.shell.notice.call_args.args[0])
            self.assertTrue(d.shell.notice.call_args.kwargs["test"])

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
