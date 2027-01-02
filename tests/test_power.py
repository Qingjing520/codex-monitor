"""All shutdown tests use injected doubles and a synthetic clock."""

import os
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from monitor import power


class PowerTests(unittest.TestCase):
    def setUp(self):
        self.clock = self.enterContext(
            patch.object(power.time, "monotonic", return_value=0)
        )
        self.enterContext(patch.object(power.threading.Thread, "start"))
        self.rows = {"main": ("done", 1), "historical": ("unsuccessful", 1)}
        self.stores = {"store"}
        self.execute = Mock()
        self.plan = power.Plan(
            lambda: (self.stores.copy(), self.rows.copy()), self.execute, Mock()
        )

    def arm(self):
        info = self.plan.prepare()
        self.assertFalse(self.plan.status()["enabled"])
        self.plan.confirm(info["token"])
        self.run = self.plan.run

    def tick(self, second):
        self.clock.return_value = second
        return self.plan._check(self.run)

    def test_disabled_expiry_one_use_and_cancel(self):
        with self.assertRaises(power.Refused):
            self.plan.confirm("invalid")
        code = self.plan.prepare()["token"]
        self.clock.return_value = 90
        with self.assertRaises(power.Refused):
            self.plan.confirm(code)
        self.arm()
        self.tick(90)
        self.plan.cancel()
        self.tick(160)
        self.assertFalse(self.plan.status()["enabled"])
        self.execute.assert_not_called()

    def test_countdown_requires_60_seconds_and_final_scan(self):
        self.rows["agent"] = ("waiting", 2)
        self.arm()
        self.tick(0)
        self.assertIsNone(self.plan.status()["seconds"])
        self.rows["agent"] = ("done", 3)
        self.assertIn("60", self.tick(5))
        for i in range(6, 65):
            self.tick(i)
        self.execute.assert_not_called()
        self.rows["new"] = ("waiting", 4)
        self.tick(65)
        self.assertIsNone(self.plan.status()["seconds"])
        self.execute.assert_not_called()
        self.rows["new"] = ("done", 5)
        for i in range(66, 126):
            self.tick(i)
        self.execute.assert_not_called()
        self.tick(126)
        self.tick(128)
        self.execute.assert_called_once_with()
        self.assertFalse(self.plan.status()["enabled"])

    def test_resume_and_between_poll_activity_reset_grace(self):
        self.arm()
        self.tick(1)
        self.tick(200)
        self.assertEqual(self.plan.status()["seconds"], 60)
        self.tick(205)
        self.rows["main"] = ("done", 2)
        self.tick(210)
        self.assertEqual(self.plan.status()["seconds"], 60)
        self.execute.assert_not_called()

    def test_failed_turn_waits_for_other_work_then_shuts_down(self):
        self.rows = {"main": ("waiting", 1), "agent": ("waiting", 1)}
        self.arm()
        self.tick(0)
        self.rows["main"] = ("unsuccessful", 2)
        for i in range(1, 70):
            self.tick(i)
        self.assertTrue(self.plan.status()["enabled"])
        self.assertIsNone(self.plan.status()["seconds"])
        self.execute.assert_not_called()
        self.rows["agent"] = ("unsuccessful", 3)
        self.assertIn("60", self.tick(70))
        for i in range(71, 130):
            self.tick(i)
        self.execute.assert_not_called()
        self.tick(130)
        self.execute.assert_called_once()

    def test_last_moment_aborted_turn_restarts_grace_without_disarming(self):
        self.arm()
        for i in range(60):
            self.tick(i)
        self.rows["short"] = ("unsuccessful", 60)
        self.tick(60)
        self.assertEqual(self.plan.status()["seconds"], 60)
        self.execute.assert_not_called()
        for i in range(61, 121):
            self.tick(i)
        self.execute.assert_called_once()

    def test_loss_of_active_sessions_or_store_holds_until_recovery(self):
        for reason in ("missing", "scope", "empty"):
            with self.subTest(reason=reason):
                self.rows = {"main": ("waiting", 1)}
                self.arm()
                self.tick(0)
                if reason == "missing":
                    self.rows = {"other": ("done", 2)}
                elif reason == "scope":
                    self.stores.clear()
                else:
                    self.rows.clear()
                self.tick(2)
                self.assertTrue(self.plan.status()["enabled"])
                self.assertIsNone(self.plan.status()["seconds"])
                self.execute.assert_not_called()
                self.stores.add("store")
                self.rows["main"] = ("done", 3)
                self.tick(4)
                self.assertEqual(self.plan.status()["seconds"], 60)
                self.plan.cancel()

    def test_scan_failure_holds_and_recovers(self):
        self.arm()
        self.tick(0)
        with patch.object(self.plan, "inspect", side_effect=OSError()), patch.object(
            self.run, "is_set", side_effect=[False, True]
        ), patch.object(self.run, "wait"):
            self.plan._watch(self.run)
        self.assertTrue(self.plan.status()["enabled"])
        self.assertIsNone(self.plan.status()["seconds"])
        self.tick(2)
        self.assertEqual(self.plan.status()["seconds"], 60)
        self.execute.assert_not_called()

    def test_unknown_state_never_counts_down(self):
        self.arm()
        self.rows["unknown"] = ("unrecognized", 3)
        for i in range(65):
            self.tick(i)
        self.assertIsNone(self.plan.status()["seconds"])
        self.execute.assert_not_called()

    def test_reminder_failure_keeps_plan(self):
        self.arm()
        self.plan.alert.side_effect = OSError()
        with patch.object(self.run, "is_set", side_effect=[False, True]), patch.object(
            self.run, "wait"
        ):
            self.plan._watch(self.run)
        self.assertTrue(self.plan.status()["enabled"])
        self.assertEqual(self.plan.status()["seconds"], 60)
        for i in range(1, 61):
            self.tick(i)
        self.execute.assert_called_once()

    def test_cancel_while_last_check_in_flight(self):
        self.arm()
        for i in range(60):
            self.tick(i)

        def inspect():
            self.plan.cancel(close=True)
            return self.stores, self.rows

        self.plan.inspect = inspect
        self.tick(60)
        self.execute.assert_not_called()
        with self.assertRaises(power.Refused):
            self.plan.prepare()

    def test_shutdown_failure_never_retries(self):
        self.execute.side_effect = OSError()
        self.arm()
        for i in range(65):
            self.tick(i)
        self.assertFalse(self.plan.status()["enabled"])
        self.assertIn("失败", self.plan.status()["message"])
        self.execute.assert_called_once()

    def test_countdown_options_bound_to_confirmation(self):
        for opts in [
            {"grace": 0},
            {"grace": True},
            {"guard": 1},
            {"wait": 2},
            {"until": "26:01"},
        ]:
            with self.assertRaises(power.Refused):
                self.plan.prepare(**opts)
        old = self.plan.prepare(grace=30)
        new = self.plan.prepare(grace=120)
        with self.assertRaises(power.Refused):
            self.plan.confirm(old["token"])
        new = self.plan.prepare(grace=120)
        self.plan.confirm(new["token"])
        self.run = self.plan.run
        for t in range(120):
            self.tick(t)
        self.execute.assert_not_called()
        self.tick(120)
        self.execute.assert_called_once()

    def test_wait_expiry_cannot_ignore_other_work(self):
        rows = power.Inspection()
        self.plan.inspect = lambda: (self.stores, rows)
        rows["main"] = ("waiting", 1)
        rows.blockers["main"] = dict(
            status="waiting",
            name="fixture",
            canExpire=True,
            pendingSince=77,
            activity=77,
        )
        t = self.plan.prepare(wait=15, grace=30)
        self.assertEqual(t["blockers"][0]["name"], "fixture")
        self.plan.confirm(t["token"])
        self.run = self.plan.run
        for i in range(0, 900, 5):
            self.tick(i)
        self.assertIsNone(self.plan.status()["seconds"])
        self.tick(900)
        self.assertEqual(self.plan.status()["seconds"], 30)
        rows["worker"] = ("waiting", 2)
        rows.blockers["worker"] = dict(status="retry", name="agent")
        for i in range(901, 940):
            self.tick(i)
        self.assertIsNone(self.plan.status()["seconds"])
        self.assertEqual(self.plan.status()["blockers"][0]["status"], "retry")
        rows["worker"] = ("done", 3)
        rows.blockers["main"]["pendingSince"] = 940
        self.tick(940)
        self.assertIsNone(self.plan.status()["seconds"])
        self.execute.assert_not_called()

    def test_wait_cutoff_only_for_existing_explicit_requests(self):
        rows = power.Inspection()
        self.plan.inspect = lambda: (self.stores, rows)
        rows["user"] = ("waiting", 1)
        rows.blockers["user"] = dict(
            canExpire=True, status="waiting", pendingSince=10, activity=10
        )
        self.arm()
        self.plan.options["cutoff"] = 100
        with patch.object(power.time, "time", return_value=90):
            self.tick(0)
        with patch.object(power.time, "time", return_value=105):
            self.tick(5)
            self.assertEqual(self.plan.status()["seconds"], 60)
            rows.blockers["user"]["pendingSince"] = 105
            self.tick(6)
            self.assertIsNone(self.plan.status()["seconds"])
        self.execute.assert_not_called()

    def test_guard_resets_late_countdown(self):
        self.plan.scripts = Mock(return_value=[])
        self.plan.confirm(self.plan.prepare(guard=True, grace=30)["token"])
        self.run = self.plan.run
        for i in range(30):
            self.tick(i)
        self.plan.scripts.return_value = [dict(name="python.exe", status="script")]
        self.tick(30)
        self.assertIsNone(self.plan.status()["seconds"])
        self.assertEqual(self.plan.status()["blockers"][0]["status"], "script")
        self.plan.scripts.return_value = []
        self.tick(31)
        self.assertEqual(self.plan.status()["seconds"], 30)
        self.execute.assert_not_called()

    def test_saved_report_counts_only_changed_sessions_and_no_text(self):
        rows = power.Inspection()
        self.plan.inspect = lambda: (self.stores, rows)
        rows.update({"old": ("done", 0), "private": ("waiting", 1)})
        rows.metrics["private"] = (200, ())
        rows.blockers["private"] = dict(name="never persist this")
        with tempfile.TemporaryDirectory() as tmp:
            self.plan.report_path = path = Path(tmp) / "summary.json"
            self.arm()
            self.tick(0)
            rows["private"] = ("unsuccessful", 2)
            rows.metrics["private"] = (260, (self.plan.since + 1,))
            for i in range(1, 62):
                self.tick(i)
            self.execute.assert_called_once()
            report = power.read_report(path)
            self.assertEqual(
                (
                    report["completed"],
                    report["interrupted"],
                    report["tokens"],
                    report["retries"],
                    report["result"],
                ),
                (0, 1, 60, 1, 1),
            )
            self.assertNotIn("private", path.read_text())
            self.assertNotIn("persist", path.read_text())
            self.assertFalse(
                power.Plan(Mock(), Mock(), Mock(), report_path=path).status()["enabled"]
            )

    @unittest.skipUnless(os.name == "nt", "Windows")
    def test_fixed_local_command_without_force(self):
        with patch.object(power.subprocess, "run") as invoke:
            power.shutdown_windows()
            cmd = invoke.call_args.args[0]
            self.assertTrue(cmd[0].lower().endswith(r"\system32\shutdown.exe"))
            self.assertEqual(cmd[1:], ["/s", "/t", "0"])
