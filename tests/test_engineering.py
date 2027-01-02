"""Synthetic settings, performance, language, release and privacy checks."""

import copy
import io
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

from scripts import build_windows
import monitor as m

eng = m.eng
en = m.english


def sample():
    key = "a" * 24 + "/00000000-1111-2222-3333-444444444444"
    return dict(
        schema=1,
        settings={
            "theme": "auto",
            "language": "zh",
            "theme-times": {"light": "07:00", "dark": "19:00"},
        },
        library=[
            [
                key,
                {
                    "star": True,
                    "pin": False,
                    "labels": [{"name": "示例", "color": "#333333"}],
                    "ack": "waiting/0/101.5",
                },
            ]
        ],
    )


class ShowcaseTests(unittest.TestCase):
    def test_bilingual_downloads_and_local_artwork(self):
        root = Path(__file__).resolve().parents[1]
        base = "https://github.com/Qingjing520/codex-monitor/releases/latest/download/"
        assets = {"CodexMonitor.exe", "CodexMonitor-Windows-x64.zip", "SHA256SUMS.txt"}
        for name, sibling, picture in (
            ("README.md", "README.en.md", "docs/overview.svg"),
            ("README.en.md", "README.md", "docs/overview-en.svg"),
        ):
            with self.subTest(readme=name):
                doc = (root / name).read_text(encoding="utf-8")
                self.assertIn(f'href="{sibling}"', doc)
                self.assertIn(f"]({picture})", doc)
                self.assertEqual(set(re.findall(re.escape(base) + r"([^)\s]+)", doc)), assets)
                for ref in re.findall(r'(?:src="|href="|\]\()([^")]+)', doc):
                    if not ref.startswith(("https://", "#")):
                        self.assertTrue((root / ref).is_dir() if ref.endswith("/") else (root / ref).is_file(), ref)
                svg = (root / picture).read_text(encoding="utf-8")
                tree = ET.fromstring(svg)
                self.assertEqual(tree.tag, "{http://www.w3.org/2000/svg}svg")
                self.assertNotRegex(svg.lower(), r"<script|href\s*=|url\s*\(|@import|file:|[a-z]:[\\/]users[\\/]")


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.store = eng.Backups(self.folder, 21500)

    def test_atomic_backups_conflict_and_recovery(self):
        a = sample()
        b = copy.deepcopy(a)
        b["settings"]["language"] = "en"
        first = self.store.save(a, "")
        self.assertIsNone(self.store.save(b, ""))
        second = self.store.save(b, first["revision"])
        self.assertEqual(second["previous"], a)
        self.store.path.write_bytes(b"{")
        recovered = self.store.state()
        self.assertTrue(recovered["recovered"])
        self.assertEqual(recovered["backup"], a)
        self.assertFalse(self.store.save(a, recovered["revision"])["recovered"])
        self.assertIsNone(eng.Backups(self.folder, 21501).state()["backup"])

    def test_failed_write_preserves_last_valid_backup_and_timestamp(self):
        first = self.store.save(sample(), "")
        self.assertIsInstance(first["savedAt"], int)
        self.assertIsNone(first["previousAt"])
        updated = sample()
        updated["settings"]["theme"] = "dark"
        with patch.object(eng.os, "replace", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.store.save(updated, first["revision"])
        self.assertEqual(self.store.state(), first)
        self.assertEqual(list(self.folder.iterdir()), [self.store.path])
        second = self.store.save(updated, first["revision"])
        self.assertIsInstance(second["previousAt"], int)
        self.assertEqual(second["previous"], first["backup"])

    def test_invalid_documents_and_large_files(self):
        for key, value in (
            ("theme", "neon"),
            ("theme-times", {"light": "00:00", "dark": "00:00"}),
            ("token", "secret"),
            ("shutdown", "on"),
            ("language", "other"),
        ):
            doc = sample()
            doc["settings"][key] = value
            with self.assertRaises(ValueError):
                eng.validate(doc)
        doc = sample()
        doc["library"] *= 2
        with self.assertRaises(ValueError):
            eng.validate(doc)
        self.store.path.write_bytes(b"x" * (eng.MAX_CONFIG + 1))
        self.assertIsNone(self.store.state()["backup"])
        doc = sample()
        doc["library"][0][1]["labels"][0]["color"] = "url(bad)"
        with self.assertRaises(ValueError):
            eng.validate(doc)

    def test_diagnostics_allowlist(self):
        obj = {
            "rows": [{"status": "busy", "name": "PRIVATE", "id": "PRIVATE"}],
            "warnings": ["PRIVATE"],
            "compatibility": {
                "versions": ["0.180.2", "PRIVATE"],
                "paths": ["PRIVATE"],
                "stateSchema": 1,
            },
        }
        report = eng.diagnostics(obj, False, 4096, eng.LogCursor())
        self.assertNotIn("PRIVATE", json.dumps(report))
        self.assertEqual(
            report["compatibility"], {"versions": ["0.180.2"], "stateSchema": 1}
        )
        self.assertEqual(report["statusCounts"]["busy"], 1)

    def test_idle_and_alert_intervals(self):
        self.assertEqual(eng.interval({"rows": []}), 20)
        for state in ("busy", "tool", "waiting", "recent", "retry"):
            self.assertEqual(eng.interval({"rows": [{"status": state}]}), 5)
        self.assertEqual(eng.interval({"rows": [{"status": "done"}]}), 20)
        self.assertEqual(eng.interval({"rows": [], "warnings": ["read error"]}), 5)

    def test_incremental_cursor_resets_and_fresh_verification(self):
        path = self.folder / "logs.sqlite"
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.execute(
            "create table logs (id integer primary key,thread_id,ts,ts_nanos,process_uuid)"
        )
        db.execute("insert into logs values(1,'t',20,0,'old')")
        c = eng.LogCursor()
        sql = []
        db.set_trace_callback(sql.append)

        def read(fresh=False):
            return c.read(
                db,
                path,
                ["t", "u"],
                db.execute("select max(id) from logs").fetchone()[0],
                fresh=fresh,
            )

        self.assertEqual(read()["t"], (20, "old"))
        sql.clear()
        read()
        self.assertFalse(any("order by" in q for q in sql))
        db.executemany(
            "insert into logs values(?,?,?,?,?)",
            [(2, "t", 19, 5, "late"), (3, "u", 22, 0, "new")],
        )
        self.assertEqual(read(), {"t": (20, "old"), "u": (22, "new")})
        self.assertEqual(c.delta, 2)
        db.execute("update logs set process_uuid='changed' where id=1")
        self.assertEqual(read(True)["t"], (20, "changed"))
        db.execute("update logs set process_uuid='rotated' where id=3")
        self.assertEqual(read()["u"], (22, "rotated"))
        db.execute("delete from logs where id>1")
        self.assertEqual(read()["u"], (0, None))
        self.assertEqual(c.resets, 3)

    def test_incompatible_schema_warns_and_blocks_management(self):
        db = sqlite3.connect(self.folder / "state_1.sqlite")
        db.execute("create table threads (id,updated_at,rollout_path)")
        db.execute("insert into threads values('t',1,null)")
        db.commit()
        db.close()
        db = sqlite3.connect(self.folder / "logs_1.sqlite")
        db.execute("create table logs (id)")
        db.close()
        counts = dict(logSchema=0, stateSchema=0)
        warnings = []
        rows = m.collect(self.folder, {}, 10, warnings, compatibility=counts)
        self.assertTrue(warnings and rows[0]["blocked"])
        self.assertEqual(counts["logSchema"], 1)
        with self.assertRaises(ValueError):
            m.collect(self.folder, {}, 10, [], target="t")
        db = sqlite3.connect(self.folder / "state_1.sqlite")
        db.execute("drop table threads")
        db.close()
        with self.assertRaises(ValueError):
            m.collect(self.folder, {}, 10, [], compatibility=counts)
        self.assertEqual(counts["stateSchema"], 1)

    def test_observed_versions_are_numeric(self):
        with patch.object(m.usage, "observed_versions", set()):
            for value in ("0.182.0", "secret", None):
                header = dict(
                    type="session_meta", payload=dict(id="a", cli_version=value)
                )
                m.usage.read_header(io.BytesIO(json.dumps(header).encode()), "a")
            self.assertEqual(m.usage.observed_versions, {"0.182.0"})

    def test_english_keeps_user_content_and_original_snapshot(self):
        original = dict(
            rows=[
                {
                    "name": "已归档",
                    "provider": "完成",
                    "client": "CLI",
                    "evidence": "本轮完成",
                    "retry": [(1, "其他")],
                }
            ],
            network=[
                dict(
                    state="波动",
                    codes={"超时": 1},
                    episodes=[{"codes": {"连接失败": 1}}],
                )
            ],
        )
        result = en.status(original)
        self.assertEqual(result["rows"][0]["name"], "已归档")
        self.assertEqual(result["rows"][0]["evidence"], "Turn completed")
        self.assertEqual(original["network"][0]["state"], "波动")
        self.assertEqual(result["network"][0]["codes"]["Timeouts"], 1)
        for path, file in (("/", "index.html"), ("/app.js", "app.js")):
            translated = en.asset((m.ASSETS / "ui" / file).read_bytes(), path).decode()
            self.assertIsNone(re.search("[一-龥]", translated))
        self.assertEqual(
            en.plan({"message": "正在核对所有会话"})["message"], "Checking all sessions"
        )

    def test_manual_check_uses_fixed_origin(self):
        doc = dict(
            draft=False,
            prerelease=False,
            tag_name="v2.10.0",
            html_url="https://invalid.test",
        )
        with patch.object(eng.urllib.request, "build_opener") as builder:

            def check():
                builder.return_value.open.return_value = io.BytesIO(
                    json.dumps(doc).encode()
                )
                return eng.latest()

            result = check()
            self.assertTrue(result["newer"])
            self.assertEqual(
                result["url"], f"https://github.com/{eng.REPO}/releases/tag/v2.10.0"
            )
            doc["tag_name"] = "v1.0.0"
            self.assertFalse(check()["newer"])
            doc["tag_name"] = "../bad"
            with self.assertRaises(ValueError):
                check()
            doc.update(tag_name="v2.0.0", prerelease=True)
            with self.assertRaises(ValueError):
                check()

    def test_signing_is_required_when_requested(self):
        tool = self.folder / "test-tool.exe"
        tool.touch()
        exe = self.folder / "candidate.exe"
        with patch.object(subprocess, "run") as run:
            with self.assertRaises(ValueError):
                build_windows.sign_windows(exe, "bad", tool)
            run.assert_not_called()
            build_windows.sign_windows(exe, "1" * 40, tool)
            sign, verify = [c.args[0] for c in run.call_args_list]
            self.assertIn("/tr", sign)
            self.assertEqual(sign.count("SHA256"), 2)
            self.assertIn("/tw", verify)
            run.side_effect = subprocess.CalledProcessError(1, "sign")
            with self.assertRaises(subprocess.CalledProcessError):
                build_windows.sign_windows(exe, "2" * 40, tool)
