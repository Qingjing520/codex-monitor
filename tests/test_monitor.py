import io
import json
import os
import sqlite3
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import zstandard

import monitor
from monitor import history


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name).resolve()
        self.tid = str(uuid.uuid4())
        self.store = monitor.store_id(self.root)
        self.path = (
            self.root
            / "archived_sessions"
            / ("rollout-2026-01-01T00-00-00-" + self.tid + ".jsonl")
        )
        self.path.parent.mkdir()
        self.data = [dict(type="session_meta", payload={"id": self.tid})]

    def test_collaboration_is_opt_in_and_follows_claim_lifetime(self):
        active = self.root / "project" / "Collaboration" / "active"
        active.mkdir(parents=True)
        record = active / "task-example.json"
        data = dict(owner="CLI", task="example", start="2026-01-01", paths=["example.py"])
        record.write_text(json.dumps(data), encoding="utf-8")
        warnings = []
        with patch.object(monitor, "BASE", self.root):
            self.assertEqual(monitor.claims(warnings), [])
            config = self.root / "projects.json"
            config.write_text(json.dumps([str(active.parent.parent)]), encoding="utf-8")
            claims = monitor.claims(warnings)
            self.assertEqual([c["task"] for c in claims], ["example"])
            record.unlink()
            self.assertEqual(monitor.claims(warnings), [])
            self.assertEqual(warnings, [])

    def message(self, kind, text):
        item = dict(type=kind, content=[dict(type="text", text=text)])
        self.data.append(
            dict(type="event_msg", payload=dict(type="item_completed", item=item))
        )

    def raw(self):
        return b"\n".join(json.dumps(rec).encode() for rec in self.data) + b"\n"

    def test_resume_profiles_are_optional_and_shell_safe(self):
        with patch.object(monitor, "BASE", self.root):
            config = self.root / "resume-profiles.json"
            self.assertEqual(monitor.resume_profiles(), {})
            for invalid in ("[", "[]", "true", " " * 65537):
                config.write_text(invalid, encoding="utf-8")
                self.assertEqual(monitor.resume_profiles(), {})
            config.write_text(
                json.dumps(
                    {
                        "Demo": "work_1.dev-sample",
                        "other": None,
                        "bad": "x & echo text",
                        "arg": "--help",
                        "line": "x\n",
                    }
                ),
                encoding="utf-8-sig",
            )
            self.assertEqual(monitor.resume_profiles(), {"demo": "work_1.dev-sample"})

    def test_optional_homes_are_local_and_deduplicated(self):
        extra = self.root / "example"
        config = self.root / "homes.json"
        with (
            patch.object(monitor, "BASE", self.root),
            patch.object(monitor, "HOME", self.root),
            patch.dict(os.environ, {"CODEX_HOME": ""}),
        ):
            default = self.root / ".codex"
            self.assertEqual(list(monitor.stores().values()), [default])
            config.write_text(
                json.dumps([str(default), str(extra)]), encoding="utf-8-sig"
            )
            self.assertEqual(list(monitor.stores().values()), [default, extra])
            config.write_text('["relative"]', encoding="utf-8")
            warnings = []
            self.assertEqual(list(monitor.stores(warnings).values()), [default])
            self.assertTrue(warnings)

    def test_visible_messages_only(self):
        self.message("UserMessage", "Hello")
        self.message("CommandExecution", "not visible")
        self.message("Reasoning", "not visible")
        self.message("AgentMessage", "password=example_value")
        messages, skipped = history.read_log(io.BytesIO(self.raw()), self.tid)
        self.assertEqual(skipped, 0)
        self.assertEqual([x["role"] for x in messages], ["user", "assistant"])
        self.assertNotIn("example_value", messages[-1]["text"])
        with self.assertRaises(history.HistoryError):
            history.read_log(io.BytesIO(self.raw()), str(uuid.uuid4()))

    def test_pagination_and_rollback(self):
        for n in range(36):
            self.message("UserMessage", "Example " + str(n))
        self.data.append(
            dict(type="event_msg", payload=dict(type="thread_rolled_back", num_turns=1))
        )
        self.path.write_bytes(self.raw())
        page = history.load_page(self.root, self.tid, str(self.path), {})
        self.assertTrue(page["more"])
        self.assertEqual(page["total"], 35)
        self.assertEqual(page["messages"][-1]["text"], "Example 34")
        first = page["messages"][0]["no"]
        older = history.load_page(
            self.root, self.tid, str(self.path), dict(before=str(first))
        )
        self.assertEqual(len(older["messages"]), 5)

    def test_archived_fixture(self):
        self.message("UserMessage", "sample message")
        Path(str(self.path) + ".zst").write_bytes(
            zstandard.ZstdCompressor().compress(self.raw())
        )
        db = sqlite3.connect(self.root / "state_1.sqlite")
        try:
            db.execute(
                "create table threads(id text, source text, rollout_path text, archived int, updated_at int)"
            )
            db.execute(
                "insert into threads values(?,?,?,1,1)",
                (self.tid, "cli", str(self.path)),
            )
            db.commit()
        finally:
            db.close()
        with patch.object(monitor, "stores", return_value={self.store: self.root}):
            page = monitor.history_page(
                dict(root=self.store, id=self.tid, query="sample")
            )
            self.assertEqual(page["matched"], 1)
            self.assertTrue(monitor.collect(self.root, {}, 1, [])[0]["blocked"])
            with self.assertRaises(monitor.Refused):
                monitor.history_page(dict(root="unknown", id=self.tid))

    def test_mismatched_confirmation_is_rejected_and_consumed(self):
        req = dict(action="archive", root=self.store, id=self.tid, version="v1")
        with (
            patch.object(monitor, "stores", return_value={self.store: self.root}),
            patch.object(
                monitor,
                "validate_target",
                return_value={"name": "test", "cwd": "", "home": "test"},
            ),
            patch.object(monitor.subprocess, "run") as run,
        ):
            token = monitor.perform(req, True)["token"]
            for action in ("delete", "archive"):
                with self.assertRaises(monitor.Refused):
                    monitor.perform(
                        dict(id=self.tid, action=action, token=token), False
                    )
            run.assert_not_called()

    def create_session(self, archived=False):
        """Provide an empty logs table to exercise the missing PID case."""
        db = sqlite3.connect(self.root / "state_1.sqlite")
        try:
            db.execute(
                "create table threads(id text, source text, rollout_path text, archived int, updated_at int)"
            )
            db.execute(
                "insert into threads values(?,?,?,?,1)",
                (self.tid, "cli", str(self.path), int(archived)),
            )
            db.commit()
        finally:
            db.close()
        db = sqlite3.connect(self.root / "logs_1.sqlite")
        try:
            db.execute(
                "create table logs(id int,thread_id text,ts int,ts_nanos int,"
                "process_uuid text,target text,level text,feedback_log_body text)"
            )
            db.commit()
        finally:
            db.close()
        cli = patch.object(monitor, "CLI", Path(__file__))
        cli.start()
        self.addCleanup(cli.stop)

    def event(self, kind, **values):
        self.data.append(
            dict(
                type="event_msg",
                timestamp="2026-01-01T00:00:00Z",
                payload=dict(type=kind, **values),
            )
        )

    def current_row(self):
        return monitor.collect(self.root, {}, 1800000000, [])[0]

    def power_result(self):
        with patch.object(monitor, "stores", return_value={self.store: self.root}):
            return monitor.inspect_work()[1][self.store, self.tid][0]

    def test_power_counts_hidden_agent_and_archived_work(self):
        self.create_session(archived=True)
        with sqlite3.connect(self.root / "state_1.sqlite") as db:
            db.execute("update threads set source='subagent'")
        db.close()
        self.event("task_complete")
        self.event("task_started")
        self.path.write_bytes(self.raw())
        self.assertEqual(monitor.collect(self.root, {}, 1800000000, []), [])
        self.assertEqual(self.power_result(), "waiting")
        self.event("task_complete")
        self.path.write_bytes(self.raw())
        self.assertEqual(self.power_result(), "done")
        self.event("task_complete", error={"message": "synthetic"})
        self.path.write_bytes(self.raw())
        self.assertEqual(self.power_result(), "unsuccessful")
        self.event("turn_aborted")
        self.path.write_bytes(self.raw())
        self.assertEqual(self.power_result(), "unsuccessful")

    def test_power_missing_or_unindexed_data(self):
        self.create_session()
        self.event("task_complete")
        self.path.write_bytes(self.raw() + b'{"bad":')
        self.assertEqual(self.power_result(), "waiting")
        self.path.write_bytes(self.raw())
        self.assertEqual(self.power_result(), "done")
        other = self.path.with_name("rollout-other.jsonl")
        other.write_bytes(self.raw())
        with self.assertRaises(ValueError):
            self.power_result()
        other.unlink()
        (self.root / "logs_1.sqlite").unlink()
        with self.assertRaises(ValueError):
            self.power_result()

    def test_power_retrying_and_exhausted_events(self):
        self.create_session()
        self.event("task_complete")
        for kind, fields, expected in [
            ("stream_error", {}, "waiting"),
            ("error", {"will_retry": True}, "waiting"),
            (
                "error",
                {"willRetry": True, "codexErrorInfo": "responseTooManyFailedAttempts"},
                "waiting",
            ),
            ("error", {"message": "502"}, "waiting"),
            ("error", {"willRetry": False}, "unsuccessful"),
            (
                "error",
                {"codex_error_info": {"response_too_many_failed_attempts": {}}},
                "unsuccessful",
            ),
            (
                "error",
                {"codexErrorInfo": {"responseTooManyFailedAttempts": {}}},
                "unsuccessful",
            ),
            ("task_started", {}, "waiting"),
            ("turn_aborted", {}, "unsuccessful"),
        ]:
            with self.subTest(kind=kind, fields=fields):
                self.event(kind, **fields)
                self.path.write_bytes(self.raw())
                self.assertEqual(self.power_result(), expected)

    def test_new_pending_tool_after_older_end_blocks_shutdown(self):
        self.create_session()
        self.event("task_complete")
        self.data.append(
            dict(
                type="response_item",
                timestamp="2026-01-01T00:00:02Z",
                payload=dict(type="function_call", name="exec_command", call_id="one"),
            )
        )
        self.path.write_bytes(self.raw())
        self.assertEqual(self.power_result(), "waiting")
        self.assertTrue(self.current_row()["blocked"])

    def test_checked_wait_metadata_never_ignores_parallel_tools(self):
        self.create_session()
        self.event("task_started")
        self.event("exec_approval_request", call_id="a")
        self.path.write_bytes(self.raw())
        with sqlite3.connect(self.root / "logs_1.sqlite") as c:
            c.execute(
                "insert into logs values(1,?,1767225600,0,'pid:11:test','other','INFO','')",
                (self.tid,),
            )
        c.close()
        with (
            patch.object(monitor, "stores", return_value={self.store: self.root}),
            patch.object(monitor, "processes", return_value={11: 1}),
        ):

            def check():
                return monitor.inspect_work()[1].blockers[self.store, self.tid]

            self.assertTrue(check()["canExpire"])
            self.event("exec_command_begin", call_id="b")
            self.path.write_bytes(self.raw())
            self.assertFalse(check()["canExpire"])
            self.assertEqual(check()["tools"], 1)

    def test_recent_retry_history_does_not_duplicate_or_drive_status(self):
        self.create_session()
        self.event("task_complete")
        self.path.write_bytes(self.raw())
        db = sqlite3.connect(self.root / "logs_1.sqlite")
        self.addCleanup(db.close)
        now = 1767225700
        db.execute(
            "insert into logs values(1,?,?,0,null,'codex_core::responses_retry','WARN',?)",
            (self.tid, now - 10, 'private ' + 'x' * 1000 + ' error_kind="stream"'),
        )
        db.commit()
        with (
            patch.object(monitor, "stores", return_value={self.store: self.root}),
            patch.object(monitor, "processes", return_value={}),
            patch.object(monitor, "TICKET_DIR", self.root),
            patch.object(monitor.time, "time", return_value=now),
        ):
            def read():
                return monitor.snapshot()["rows"][0]
            first = read()
            self.assertEqual(first["retry"], [(now - 10, "流式响应异常")])
            self.assertNotIn("private", repr(first["retry"]))
            self.assertEqual(read()["retry"], first["retry"])
            db.execute("delete from logs")
            db.commit()
            recovered = read()
            self.assertEqual(recovered["retry"], first["retry"])
            self.assertNotEqual(recovered["status"], "retry")
            self.assertEqual(self.power_result(), "done")
        with (
            patch.object(monitor, "stores", return_value={self.store: self.root}),
            patch.object(monitor, "processes", return_value={}),
            patch.object(monitor, "TICKET_DIR", self.root),
            patch.object(monitor.time, "time", return_value=now + 86400),
        ):
            self.assertEqual(read()["retry"], [])

    def test_power_rechecks_replaced_log_even_without_dashboard_poll(self):
        self.create_session()
        self.event("task_complete")
        self.path.write_bytes(self.raw())
        db = sqlite3.connect(self.root / "logs_1.sqlite")
        self.addCleanup(db.close)
        with patch.object(monitor.time, "time", return_value=1767225605):
            db.execute(
                "insert into logs values(1,?,1767225602,0,NULL,'ordinary','WARN','')",
                (self.tid,),
            )
            db.commit()
            self.assertEqual(self.power_result(), "done")
            db.execute("delete from logs")
            db.execute(
                "insert into logs values(1,?,1767225602,0,NULL,'codex_core::responses_retry','WARN','http_status_code=503')",
                (self.tid,),
            )
            db.commit()
            self.assertEqual(self.power_result(), "waiting")
            db.execute("update logs set target='ordinary',feedback_log_body=''")
            db.commit()
            self.assertEqual(self.power_result(), "done")

    def test_same_second_retry_order_and_late_failure_log(self):
        self.create_session()
        self.event("task_complete", error={"message": "retry limit"})
        self.data[-1]["timestamp"] = "2026-01-01T00:00:00.500Z"
        self.path.write_bytes(self.raw())
        db = sqlite3.connect(self.root / "logs_1.sqlite")
        self.addCleanup(db.close)

        def log(i, ns, target, message):
            db.execute(
                "insert into logs values(?,?,1767225600,?,NULL,?,'WARN',?)",
                (i, self.tid, ns, target, message),
            )
            db.commit()

        with patch.object(monitor.time, "time", return_value=1767225601):
            log(1, 200000000, "codex_core::responses_retry", "http_status_code=503")
            log(2, 600000000, "codex_core::session::turn", "stream disconnected")
            self.assertEqual(self.power_result(), "unsuccessful")
            log(3, 700000000, "codex_core::responses_retry", "http_status_code=503")
            self.assertEqual(self.power_result(), "waiting")
            self.event("turn_aborted")
            self.data[-1]["timestamp"] = "2026-01-01T00:00:00.900Z"
            self.path.write_bytes(self.raw())
            self.assertEqual(self.power_result(), "unsuccessful")

    def test_missing_pid_cannot_authorize_an_open_turn(self):
        self.create_session()
        self.event("task_complete")
        self.path.write_bytes(self.raw())
        closed = self.current_row()
        self.assertFalse(closed["blocked"])
        for kind in ["task_started", "user_message", "error"]:
            with self.subTest(kind=kind):
                self.event(kind)
                self.path.write_bytes(self.raw())
                row = self.current_row()
                self.assertTrue(row["blocked"])
                self.assertNotEqual(row["version"], closed["version"])
                with patch.object(monitor, "processes", return_value={}):
                    for action in ("archive", "delete"):
                        with self.assertRaises(monitor.Refused):
                            monitor.validate_target(
                                action, self.root, self.tid, row["version"]
                            )
        self.event("turn_aborted")
        self.path.write_bytes(self.raw())
        self.assertFalse(self.current_row()["blocked"])
        self.event("item_completed", item={"type": "UserMessage"})
        self.path.write_bytes(self.raw())
        self.assertTrue(self.current_row()["blocked"])

    def test_older_archive_and_truncated_files(self):
        self.create_session(archived=True)
        empty = self.current_row()
        self.assertTrue(empty["blocked"])
        self.assertFalse(empty["restoreBlocked"])
        self.event("task_complete")
        self.path.write_bytes(self.raw() + b'{"type":"event_msg"')
        self.assertTrue(self.current_row()["blocked"])
        self.path.unlink()
        compressed = Path(str(self.path) + ".zst")
        closed = zstandard.ZstdCompressor().compress(self.raw())
        compressed.write_bytes(closed)
        self.assertFalse(self.current_row()["blocked"])
        self.event("task_started")
        next_frame = zstandard.ZstdCompressor().compress(self.raw())
        for chunk in (next_frame, next_frame[:-3]):
            compressed.write_bytes(closed + chunk)
            row = self.current_row()
            self.assertTrue(row["blocked"])
            self.assertFalse(row["restoreBlocked"])

    def test_retry_newer_than_last_completion(self):
        self.create_session()
        self.event("task_complete")
        self.path.write_bytes(self.raw())
        db = sqlite3.connect(self.root / "logs_1.sqlite")
        try:
            db.execute(
                "insert into logs values (1, ?, 1800000000, 0, NULL,"
                "'codex_core::responses_retry', 'WARN', 'http_status_code=503')",
                (self.tid,),
            )
            db.commit()
        finally:
            db.close()
        self.assertTrue(self.current_row()["blocked"])
        with patch.object(monitor.time, "time", return_value=1800000000):
            self.assertEqual(self.power_result(), "waiting")

    def test_failure_invalidates_confirmation_after_old_completion(self):
        self.create_session()
        self.event("task_complete")
        self.path.write_bytes(self.raw())
        row = self.current_row()
        target = dict(
            root=self.store, id=self.tid, action="delete", version=row["version"]
        )
        with (
            patch.object(monitor.time, "time", return_value=1800000000),
            patch.object(monitor, "processes", return_value={}),
            patch.object(monitor, "stores", return_value={self.store: self.root}),
            patch.object(monitor.subprocess, "run") as run,
        ):
            token = monitor.perform(target, True)["token"]
            db = sqlite3.connect(self.root / "logs_1.sqlite")
            try:
                db.execute(
                    "insert into logs values (1, ?, ?, 0, NULL,"
                    "'codex_core::session::turn', 'ERROR', 'stream disconnected')",
                    (self.tid, int(monitor.time.time())),
                )
                db.commit()
            finally:
                db.close()
            with self.assertRaises(monitor.Refused):
                monitor.perform(dict(target, token=token), False)
            run.assert_not_called()

    def test_session_states(self):
        self.assertEqual(
            monitor.state([(10, "task_complete")], 10, False, [], 20, 0), "done"
        )
        self.assertEqual(
            monitor.state([(10, "task_started")], 10, True, [], 20, 0), "busy"
        )
        self.assertEqual(monitor.state([], 10, True, [(10, "503")], 20, 0), "retry")


if __name__ == "__main__":
    unittest.main()
