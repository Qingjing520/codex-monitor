"""Synthetic checks for display-only analysis and private history tools."""

from datetime import datetime, timezone
import json
import sqlite3
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
import zstandard
import monitor as m

ins = m.insights
NOW = 1800000000


def record(age, kind, typ="event_msg", **payload):
    ts = datetime.fromtimestamp(NOW - age, timezone.utc).isoformat()
    return (
        json.dumps(dict(timestamp=ts, type=typ, payload=dict(type=kind, **payload)))
        + "\n"
    ).encode()


class ActivityTests(unittest.TestCase):
    def test_explicit_exhaustion_and_late_output(self):
        failed = record(
            5,
            "stream_error",
            codex_error_info={"response_too_many_failed_attempts": {}},
        )
        self.assertEqual(self.state(failed)[0], "failed")
        self.assertEqual(
            self.state(
                record(8, "task_complete"),
                record(3, "function_call_output", "response_item", call_id="stale"),
            )[0],
            "done",
        )
        self.assertEqual(
            self.state(record(2, "request_user_input"), live=False)[0], "waiting"
        )
        self.assertEqual(self.state(record(4, "turn_interrupted"))[0], "stop")

    def test_long_turn_beyond_display_tail_does_not_change_power_events(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            tid = str(uuid.uuid4())
            path = root / "sessions" / ("rollout-2026-01-01T00-00-00-" + tid + ".jsonl")
            path.parent.mkdir()
            path.write_bytes(
                record(1300, "meta", "session_meta", id=tid)
                + record(1200, "task_started")
                + record(
                    1100,
                    "function_call_output",
                    "response_item",
                    output="x" * m.TAIL_SIZE,
                )
                + record(1000, "function_call", "response_item", call_id="latest")
            )
            m.events(root, str(path), tid)
            self.assertEqual(m.activity_cache[root, tid][1]["start"], NOW - 1200)
            self.assertEqual(m.events(root, str(path), tid, strict=True)[1], [])

    def state(self, *chunks, live=True, retry=(), failure=0):
        info = ins.activity(b"".join(chunks))
        return ins.describe(info, "offline", live, retry, failure, NOW)

    def test_long_running_tool_needs_a_live_process(self):
        seq = [
            record(1200, "task_started"),
            record(
                1100,
                "custom_tool_call",
                "response_item",
                name="exec_command",
                call_id="a",
                arguments="private",
            ),
        ]
        status, details = self.state(*seq)
        self.assertEqual(status, "tool")
        self.assertEqual(details["elapsed"], 1200)
        self.assertEqual(details["activity"], NOW - 1100)
        self.assertNotIn("private", repr(ins.activity(b"".join(seq))))
        self.assertEqual(self.state(*seq, live=False)[0], "quiet")
        self.assertEqual(
            self.state(
                *seq,
                record(900, "custom_tool_call_output", "response_item", call_id="a")
            )[0],
            "quiet",
        )

    def test_out_of_order_tools_approval_and_completion(self):
        seq = [
            record(600, "task_started"),
            record(590, "function_call", "response_item", call_id="a"),
            record(
                580,
                "function_call",
                "response_item",
                call_id="b",
                name="request_user_input",
            ),
            record(550, "function_call_output", "response_item", call_id="a"),
        ]
        self.assertEqual(self.state(*seq)[0], "waiting")
        self.assertEqual(
            self.state(
                *seq, record(1, "function_call_output", "response_item", call_id="b")
            )[0],
            "busy",
        )
        self.assertEqual(self.state(*seq, record(1, "turn_aborted"))[0], "stop")
        self.assertEqual(
            self.state(*seq, record(1, "task_complete", error="failure"))[0], "failed"
        )
        self.assertEqual(self.state(*seq, record(1, "task_complete"))[0], "done")

    def test_no_false_failure_during_retry(self):
        a = record(900, "task_started")
        self.assertEqual(
            self.state(a, record(10, "error", will_retry=True))[0], "retry"
        )
        self.assertEqual(
            self.state(a, record(10, "stream_error", will_retry=False))[0], "failed"
        )
        self.assertEqual(
            self.state(a, retry=[(NOW - 10, "503")], failure=NOW - 100)[0], "retry"
        )
        self.assertEqual(
            self.state(a, record(3, "task_complete"), retry=[(NOW - 10, "503")])[0],
            "done",
        )
        self.assertEqual(
            self.state(a, record(2, "exec_approval_request"))[0], "waiting"
        )
        self.assertEqual(
            self.state(
                a,
                record(2, "item_started", item={"type": "CommandExecution", "id": "t"}),
            )[0],
            "tool",
        )

    def test_missing_start_and_new_turn(self):
        a = record(600, "task_complete", duration_ms=77012)
        self.assertEqual(self.state(a)[1]["elapsed"], 77)
        self.assertEqual(self.state(a, record(50, "task_started"))[1]["elapsed"], 50)
        self.assertEqual(
            self.state(
                a, record(260, "task_started"), record(1, "thread_settings_applied")
            )[0],
            "quiet",
        )
        self.assertIsNone(
            self.state(b"invalid\n", record(4, "task_complete"))[1]["elapsed"]
        )


class HealthTests(unittest.TestCase):
    def test_recovery_survives_tail_eviction_restart_and_rotated_logs(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal = Path(tmp) / "events.db"
            path = Path(tmp) / "turns.jsonl"
            key = "r", "private-id"
            row = self.row(key[1])
            data = {key: [(NOW - 100, "502", True), (NOW - 60, "503", True)]}
            path.write_bytes(
                record(150, "meta", "session_meta", id=key[1])
                + record(80, "task_complete")
                + record(65, "task_complete", error=True)
                + record(45, "user_message", message="private-message") * 15
            )
            index = m.usage.UsageIndex()

            def query(samples, reader):
                signals, success = ins.journal(journal, [row], samples, NOW, reader)
                return ins.network([row], signals, NOW, success, days=30)[0]

            read = lambda k: index.read(path, k[1]).completions
            original = query(data, read)
            self.assertEqual((original["incidents"], original["retries"]), (2, 2))
            self.assertEqual(original, query({}, lambda _: ()))
            with path.open("ab") as f:
                f.write(record(10, "task_complete"))
            updated = query(data, read)
            self.assertEqual(updated["state"], "已恢复")
            self.assertEqual(updated["incidents"], 2)
            self.assertNotIn(b"private", journal.read_bytes())
            self.assertEqual(
                ins.journal(journal, [row], {}, NOW + 31 * 86400, lambda _: ())[0], {}
            )

    def test_same_second_recovery_and_multiple_threads(self):
        rows = [self.row(), self.row("b")]
        data = {
            ("r", "a"): [(NOW - 100.9, "502", True), (NOW - 100.1, "503", True)],
            ("r", "b"): [(NOW - 90, "超时", True)],
        }
        done = {("r", "a"): [NOW - 100.5, NOW - 89]}
        p = ins.network(rows, data, NOW, done)[0]
        self.assertEqual(p["incidents"], 2)
        self.assertIsNone(p["episodes"][0]["recovered"])
        done["r", "b"] = [NOW - 88]
        self.assertEqual(ins.network(rows, data, NOW, done)[0]["state"], "已恢复")

    def row(self, tid="a", provider="sample", done=0):
        return dict(
            root="r",
            id=tid,
            provider=provider,
            events=[(done, "task_complete")] if done else [],
        )

    def test_incremental_and_window(self):
        c = sqlite3.connect(":memory:")
        self.addCleanup(c.close)
        c.execute(
            "create table logs(id integer primary key,thread_id text,ts int,target text,level text,feedback_log_body text)"
        )
        for age, msg in [
            (20, 'error_kind="request_timeout"'),
            (30, "http_status_code=502 private"),
            (360000, "http_status_code=503"),
            (8 * 86400, "timeout"),
        ]:
            c.execute(
                "insert into logs values(null,'a',?,'codex_core::responses_retry','WARN',?)",
                (NOW - age, msg),
            )
        prev = ins.observations(c, (0, []), NOW)
        self.assertEqual(prev, ins.observations(c, prev, NOW))
        self.assertNotIn("private", repr(prev))
        self.assertEqual(len(prev[1]), 3)
        c.execute(
            "insert into logs values(null,'a',?,'codex_core::session::turn','ERROR','unexpected status 503')",
            (NOW - 3,),
        )
        _, seen = ins.observations(c, prev, NOW)
        p = ins.network(
            [self.row()], {("r", "a"): [(t, k, b) for t, _, k, b in seen]}, NOW
        )[0]
        self.assertEqual(p["codes"], {"502": 1, "503": 1, "超时": 1})
        self.assertEqual(
            (p["retries"], p["incidents"], p["total"], sum(p["bins"].values())),
            (2, 1, 2, 4),
        )
        self.assertEqual(p["state"], "波动")
        self.assertNotIn("rate", p)

    def test_split_on_gap_or_recovery_and_no_unrelated_success(self):
        rows = [
            self.row(done=NOW - 25),
            self.row("b", done=NOW - 1),
            self.row("c", "other"),
        ]
        data = {
            ("r", "a"): [
                (NOW - 320, "502", True),
                (NOW - 210, "503", True),
                (NOW - 30, "超时", True),
                (NOW - 15, "503", True),
            ]
        }
        q, p = ins.network(rows, data, NOW)
        self.assertEqual((q["state"], q["retries"]), ("暂无证据", 0))
        self.assertEqual(p["incidents"], 3)
        self.assertEqual(p["longest"], 110)
        self.assertEqual(p["state"], "波动")
        self.assertIsNone(p["episodes"][0]["recovered"])
        self.assertEqual(p["episodes"][1]["recovered"], NOW - 25)

    def test_only_alert_once_after_confirmed_recovery(self):
        changes = m.tray.Changes()
        data = {
            ("r", "a"): [(NOW - 60, "503", True)],
            ("r", "b"): [(NOW - 20, "502", True)],
        }

        def poll(a, b):
            net = ins.network([self.row(done=a), self.row("b", done=b)], data, NOW)
            return changes.update(dict(now=NOW, network=net, rows=[]))[2]

        self.assertFalse(poll(0, 0))
        self.assertFalse(poll(NOW - 10, 0))
        self.assertIn("服务恢复", poll(NOW - 10, NOW - 5))
        self.assertFalse(poll(NOW - 10, NOW - 5))


class LibraryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.enterContext(patch.object(m, "stores", return_value={"r": self.root}))
        db = sqlite3.connect(self.root / "state_1.sqlite")
        self.addCleanup(db.close)
        self.db = db
        db.execute("create table threads(id text,rollout_path text,source text)")

    def add(self, archive=False, agent=False):
        tid = str(uuid.uuid4())
        p = (
            self.root
            / ("archived_sessions" if archive else "sessions")
            / ("rollout-2026-01-01T00-00-00-" + tid + ".jsonl")
        )
        p.parent.mkdir(exist_ok=True)
        raw = record(
            15,
            "meta",
            "session_meta",
            id=tid,
            source="subagent" if agent else "cli",
            **({"parent_thread_id": str(uuid.uuid4())} if agent else {})
        )
        raw += record(14, "user_message", message="Needle password=exampleSecret")
        raw += record(
            10, "function_call_output", "response_item", output="hiddenOutput"
        )
        raw += record(8, "agent_message", message="NEEDLE\n" + chr(96) * 4 + "\n<img>")
        raw += record(4, "user_message", message="removedText")
        raw += record(2, "thread_rolled_back", num_turns=1)
        if archive:
            Path(str(p) + ".zst").write_bytes(zstandard.ZstdCompressor().compress(raw))
        else:
            p.write_bytes(raw)
        self.db.execute("insert into threads values(?,?,'cli')", (tid, str(p)))
        self.db.commit()
        return tid

    def test_private_search_includes_archived_skips_agent_and_invalid_paths(self):
        a = self.add()
        b = self.add(archive=True)
        self.add(agent=True)
        self.db.execute(
            "insert into threads values(?,'not-a-rollout','cli')", (str(uuid.uuid4()),)
        )
        self.db.commit()
        result = m.search_history({"query": "needle"})
        self.assertEqual(result["skipped"], 1)
        self.assertEqual({r["id"]: r["count"] for r in result["matches"]}, {a: 2, b: 2})
        for text in ["exampleSecret", "hiddenOutput", "removedText"]:
            self.assertFalse(m.search_history({"query": text})["matches"])
        with self.assertRaises(m.Refused):
            m.search_history({"query": " "})

    def test_export_respects_public_messages_and_fences(self):
        tid = self.add(archive=True)
        out = m.history_page({"id": tid, "root": "r"}, export=True)
        self.assertEqual(out["total"], 2)
        for text in ["hiddenOutput", "exampleSecret", "removedText"]:
            self.assertNotIn(text, out["markdown"])
        self.assertIn(chr(96) * 5 + "text", out["markdown"])
        self.assertIn("[已隐藏]", out["markdown"])
        with self.assertRaises(m.Refused):
            m.history_page({"id": self.add(agent=True), "root": "r"}, export=True)
