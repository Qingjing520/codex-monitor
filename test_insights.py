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
    def test_retry_classification_priority_and_redaction(self):
        for text, reason in (
            ('error_kind="request_timeout"', "超时"),
            ('error_kind="stream"', "流式响应异常"),
            ('error_kind="stream" connection reset by peer', "连接中断"),
            ('error_kind="stream" failed to lookup address', "域名解析失败"),
            ("failed to connect", "连接失败"),
            ("TLS handshake failed", "TLS 握手失败"),
            ('error_kind="network_error"', "网络传输异常"),
            ('error_kind="connection_failed"', "连接失败"),
            ('error_kind="rate_limit"', "请求限流"),
            ('error_kind="stream" http_status_code=503', "503"),
            ('error_kind="retry_limit" http_status_code=429', "429"),
            ('unexpected status 504 gateway timeout', "504"),
            ('HTTP 502', "502"),
            ('error_kind="request_timeout" http_status_code=500', "500"),
            ('error_kind="custom_private_kind"', "其他"),
            ("retrying request id=502", "其他"),
        ):
            with self.subTest(text=text):
                self.assertEqual(ins.retry_reason("private " + text), reason)

    def test_retry_refinement_keeps_multiplicity_and_survives_rotation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "health.db"
            key = ("r", "a")
            at = NOW - 5.125
            stale = (at, "其他", True)
            stream = (at, "流式响应异常", True)
            failure = (at, "502", False)
            def read(samples):
                signals, _ = ins.journal(path, [self.row()], {key: samples}, NOW, lambda _: [])
                return sorted(signals[key])
            read([stale, stale, failure, (at - .5, "其他", True)])
            refined = [stream, stale, failure, (at - .5, "其他", True)]
            self.assertEqual(read(refined), sorted(refined))
            self.assertEqual(read(refined), sorted(refined))
            self.assertEqual(read([]), sorted(refined))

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
        self.enterContext(patch.object(m, "search_cache", m.history.SearchCache()))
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

    def test_search_reuses_sanitized_rows_for_new_queries_and_pages(self):
        tid = self.add()
        self.add(archive=True)
        with patch.object(m.history, "read_file", wraps=m.history.read_file) as read:
            m.search_history({"query": "missingQuery"})
            result = m.search_history({"query": "Needle"})
            self.assertEqual([r["count"] for r in result["matches"]], [2, 2])
            page = m.history_page({"id": tid, "root": "r", "query": "nEedLe"})
            self.assertEqual([x["no"] for x in page["messages"]], [0, 1])
            page["messages"][0]["text"] = "changed"
            self.assertEqual(
                m.history_page({"id": tid, "root": "r", "before": "1"})["messages"][0][
                    "text"
                ],
                "Needle password=[已隐藏]",
            )
            self.assertEqual(read.call_count, 2)
        cache = repr(m.search_cache.entries)
        for hidden in ("removedText", "hiddenOutput", "exampleSecret", "missingQuery"):
            self.assertNotIn(hidden.casefold(), cache.casefold())

    def test_search_invalidates_appends_rollback_replacement_and_removal(self):
        tid = self.add()
        self.add(archive=True)
        path = next((self.root / "sessions").glob("*.jsonl"))

        def check():
            return m.search_history({"query": "新内容"})

        self.assertEqual(check()["matches"], [])
        with patch.object(m.history, "read_file", wraps=m.history.read_file) as read:
            with path.open("ab") as fp:
                fp.write(record(1, "user_message", message="新内容"))
            self.assertEqual(check()["matches"][0]["id"], tid)
            self.assertEqual(read.call_count, 1)
            with path.open("ab") as fp:
                fp.write(record(0, "thread_rolled_back", num_turns=1))
            self.assertEqual(check()["matches"], [])
            tmp = path.with_suffix(".new")
            tmp.write_bytes(
                record(1, "meta", "session_meta", id=tid, source="subagent")
                + record(0, "user_message", message="新内容")
            )
            tmp.replace(path)
            self.assertEqual(check()["matches"], [])
            with self.assertRaises(m.Refused):
                m.history_page({"root": "r", "id": tid})
            path.unlink()
            self.assertEqual(check(), dict(matches=[], skipped=1))

    def test_search_expiry_budget_and_forget(self):
        tid = self.add()
        m.search_history({"query": "needle"})
        cache = m.search_cache
        cache.budget = cache.size + 60
        self.add()
        with patch.object(m.history, "read_file", wraps=m.history.read_file) as read:
            for _ in range(2):
                self.assertEqual(
                    len(m.search_history({"query": "needle"})["matches"]), 2
                )
                self.assertLessEqual(cache.size, cache.budget)
            self.assertEqual(read.call_count, 2)
        cache.expire(forget=tid)
        self.assertEqual(cache.size, 0)
        m.search_history({"query": "needle"})
        cache.ttl = 0
        cache.expire()
        self.assertFalse(cache.entries)
        cache.budget = 1
        self.assertEqual(len(m.search_history({"query": "needle"})["matches"]), 2)
        self.assertEqual(cache.size, 0)

    def test_file_changes_during_scan_are_not_cached(self):
        self.add()
        original = m.history.read_file

        def append(path, *args, **kwargs):
            out = original(path, *args, **kwargs)
            with path.open("ab") as fp:
                fp.write(record(0, "agent_message", message="later message"))
            return out

        with patch.object(m.history, "read_file", side_effect=append):
            m.search_history({"query": "needle"})
        self.assertFalse(m.search_cache.entries)
        self.assertEqual(
            m.search_history({"query": "later message"})["matches"][0]["count"], 1
        )

    def test_stream_order_disconnect_and_ordinary_results(self):
        older = self.add()
        newer = self.add(archive=True)
        self.db.execute("alter table threads add column updated_at integer default 1")
        self.db.execute("update threads set updated_at=4 where id=?", (newer,))
        self.db.commit()
        req = {"query": "needle"}
        chunks = []

        def stop(batch):
            if batch["matches"]:
                raise m.SearchDisconnected()

        with self.assertRaises(m.SearchDisconnected):
            m.search_history(req, emit=stop)
        self.assertFalse(m.search_lock.locked())
        m.search_history(req, emit=chunks.append)
        self.assertFalse(chunks[0]["done"])
        self.assertTrue(chunks[-1]["done"])
        self.assertEqual(chunks[-1]["processed"], 2)
        hits = [r for c in chunks for r in c["matches"]]
        self.assertEqual([r["id"] for r in hits], [newer, older])
        self.assertEqual(hits, m.search_history(req)["matches"])

    def test_compact_events_keep_only_visible_messages(self):
        tid = self.add()
        path = next((self.root / "sessions").glob("*.jsonl"))
        with path.open("ab") as fp:
            for i, kind in enumerate(
                ("CommandExecution", "AgentMessage", "Reasoning", "UserMessage")
            ):
                item = dict(
                    type=kind,
                    id=str(i),
                    content=[dict(type="text", text="hit " + kind)],
                )
                rec = dict(
                    timestamp="2026-01-01T10:20:30Z",
                    ordinal=i,
                    type="event_msg",
                    payload=dict(
                        type="item_completed", thread_id=tid, turn_id=tid, item=item
                    ),
                )
                fp.write((json.dumps(rec, separators=(",", ":")) + "\n").encode())
        hits = m.search_history({"query": "hit"})["matches"]
        self.assertEqual(hits[0]["count"], 2)
        self.assertEqual(hits[0]["excerpt"], "hit UserMessage")
        self.assertEqual(m.search_history({"query": "needle"})["matches"], [])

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
