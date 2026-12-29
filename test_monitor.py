import io
import json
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

    def message(self, kind, text):
        item = dict(type=kind, content=[dict(type="text", text=text)])
        self.data.append(
            dict(type="event_msg", payload=dict(type="item_completed", item=item))
        )

    def raw(self):
        return b"\n".join(json.dumps(rec).encode() for rec in self.data) + b"\n"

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
        with patch.object(
            monitor, "stores", return_value={self.store: self.root}
        ), patch.object(
            monitor,
            "validate_target",
            return_value={"name": "test", "cwd": "", "home": "test"},
        ), patch.object(
            monitor.subprocess, "run"
        ) as run:
            token = monitor.perform(req, True)["token"]
            for action in ("delete", "archive"):
                with self.assertRaises(monitor.Refused):
                    monitor.perform(
                        dict(id=self.tid, action=action, token=token), False
                    )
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
