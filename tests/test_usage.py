"""End-to-end usage accounting with isolated session stores and a fixed UTC clock."""

import json
import sqlite3
import tempfile
import unittest
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import zstandard

import monitor


NOW = 1800000000
DAY = 86400


def event(kind, age=0, **payload):
    timestamp = datetime.fromtimestamp(NOW - age, timezone.utc).isoformat()
    if kind == "session_meta":
        payload["timestamp"] = timestamp
        return {"type": kind, "payload": payload, "timestamp": timestamp}
    return {
        "type": "event_msg",
        "payload": dict(type=kind, **payload),
        "timestamp": timestamp,
    }


def counter(total, recent, age=0):
    def values(tokens):
        return dict(
            total_tokens=tokens,
            input_tokens=tokens * 4 // 5,
            output_tokens=tokens - tokens * 4 // 5,
            cached_input_tokens=tokens // 2,
            reasoning_output_tokens=tokens // 10,
        )

    return event(
        "token_count",
        age,
        info=dict(total_token_usage=values(total), last_token_usage=values(recent)),
    )


def encode(*records):
    return b"".join(json.dumps(r).encode() + b"\n" for r in records)


class UsageTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.homes = {}
        self.enterContext(patch.object(monitor, "stores", return_value=self.homes))
        self.index = monitor.usage.UsageIndex()
        self.enterContext(patch.object(monitor, "usage_index", self.index))

    def session(
        self,
        *events,
        home="one",
        tid=None,
        source="cli",
        archived=False,
        folder=None,
        db_total=0,
        meta=None
    ):
        root = self.base / home
        store = monitor.store_id(root)
        self.homes[store] = root
        tid = tid or str(uuid.uuid4())
        subdir = folder or ("archived_sessions" if archived else "sessions")
        path = root / subdir / ("rollout-2026-01-01T00-00-00-" + tid + ".jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(encode(meta or event("session_meta", id=tid), *events))
        with closing(sqlite3.connect(root / "state_1.sqlite")) as db:
            db.execute(
                "create table if not exists threads (id text primary key, rollout_path text,"
                "source text, archived integer, tokens_used integer)"
            )
            db.execute(
                "insert into threads values (?,?,?,?,?)",
                (tid, str(path), source, int(archived), db_total),
            )
            db.commit()
        return store + "/" + tid, path

    def test_repeated_cumulative_snapshot_does_not_replace_last_or_its_time(self):
        key, _ = self.session(
            counter(100, 100, 2 * DAY),
            counter(120, 20, 75),
            counter(120, 999, 50),
            event("token_count", info=None),
            event("agent_message", message="synthetic private text"),
        )
        report = monitor.usage_snapshot(NOW)
        row = report["rows"][key]
        self.assertEqual(row["at"], NOW - 75)
        self.assertEqual(
            row["total"], dict(total=120, input=96, output=24, cached=60, reasoning=12)
        )
        self.assertEqual(
            row["last"], dict(total=20, input=16, output=4, cached=10, reasoning=2)
        )
        self.assertEqual(report["summary"]["day"], dict(row["last"], agent=0))
        self.assertEqual(report["summary"]["week"], dict(row["total"], agent=0))
        self.assertNotIn("synthetic private text", json.dumps(report))

    def test_windows_exclude_lower_boundary_and_future(self):
        ages = (365 * DAY, 365 * DAY - 1, 7 * DAY, 7 * DAY - 1, DAY, DAY - 1, 0, -1)
        self.session(*(counter(10 * i, 10, ago) for i, ago in enumerate(ages, 1)))
        report = monitor.usage_snapshot(NOW)
        self.assertEqual(
            [report["summary"][w]["total"] for w in ("day", "week", "year")],
            [20, 40, 60],
        )

    def assert_client_channels(self, expected, db_origins=None):
        """The session list must work before the independent usage poll runs."""
        clients = {}
        labels = {"cli": "CLI", "app": "App", "ide": "IDE", "other": "未识别"}
        for store, root in self.homes.items():
            with closing(sqlite3.connect(root / "state_1.sqlite")) as db:
                db.execute("alter table threads add column updated_at integer")
                if db_origins:
                    db.execute("alter table threads add column originator text")
                    for key, originator in db_origins.items():
                        db.execute(
                            "update threads set originator=? where id=?",
                            (originator, key.split("/")[1]),
                        )
                db.commit()
            for row in monitor.collect(root, {}, NOW, []):
                clients[store + "/" + row["id"]] = row["client"]
        report = monitor.usage_snapshot(NOW)
        self.assertEqual(clients, {k: labels[v] for k, v in expected.items()})
        self.assertEqual({k: v["channel"] for k, v in report["rows"].items()}, expected)
        self.assertEqual(set(report["channels"]), set(labels))
        return report

    def test_session_and_usage_sources_match_for_legacy_and_archived_headers(self):
        expected = {}
        for source, originator, compressed, channel in (
            ("vscode", "Codex Desktop", False, "app"),
            ("vscode", "Codex Desktop", True, "app"),
            ("vscode", "codex_vscode", True, "ide"),
            ("cli", None, False, "cli"),
            ("exec", None, True, "cli"),
        ):
            tid = str(uuid.uuid4())
            key, path = self.session(
                counter(10, 10),
                tid=tid,
                source=None if source != "vscode" else "vscode",
                archived=compressed,
                meta=event(
                    "session_meta", id=tid, source=source, originator=originator
                ),
            )
            if compressed:
                Path(str(path) + ".zst").write_bytes(
                    zstandard.ZstdCompressor().compress(path.read_bytes())
                )
                path.unlink()
            expected[key] = channel
        bare, _ = self.session(counter(5, 5), source="vscode")
        expected[bare] = "other"
        report = self.assert_client_channels(expected)
        self.assertEqual(report["channels"]["ide"]["archived"], 1)
        self.assertEqual(report["channels"]["app"]["summary"]["day"]["total"], 20)
        self.assertEqual(report["channels"]["other"]["summary"]["day"]["total"], 5)

    def test_fork_inherits_tui_but_uses_desktop_build(self):
        expected, origins, versions = {}, {}, {}
        def add(client, channel, build="0.180.0-alpha.5.1", fork=False, source="vscode"):
            tid = str(uuid.uuid4())
            meta = event("session_meta", age=100, id=tid, source=source,
                         originator=client, cli_version=build)
            if fork:
                meta["payload"]["forked_from_id"] = str(uuid.uuid4())
            key, _ = self.session(counter(15, 15), tid=tid, source=source, meta=meta)
            origins[key] = client
            expected[key] = channel
            versions[tid] = build
            return tid

        add("Codex Desktop", "app")
        parent = add("codex-tui", "app", fork=True)
        add("codex-tui", "cli")  # No fork evidence.
        add("codex-tui", "cli", source="cli", fork=True)
        add("codex-tui", "cli", build="0.178.0", fork=True)
        add("Codex Desktop", "app", build="0.179.0")
        add("codex_vscode", "ide", build="0.179.0")
        add("codex-tui", "cli", build="0.179.0", fork=True)  # Ambiguous build.
        agent = {"subagent": {"thread_spawn": {"parent_thread_id": parent}}}
        self.session(counter(10, 10), source=json.dumps(agent))
        with closing(sqlite3.connect(self.base / "one" / "state_1.sqlite")) as db:
            db.execute("alter table threads add column cli_version text")
            db.executemany("update threads set cli_version=? where id=?",
                           [(build, tid) for tid, build in versions.items()])
            db.commit()
        report = self.assert_client_channels(expected, origins)
        self.assertEqual(report["channels"]["app"]["trend"]["1"][-1]["total"], 55)
        self.assertEqual(report["channels"]["cli"]["trend"]["1"][-1]["total"], 60)
        self.assertEqual(report["trend"]["1"][-1]["total"], 130)

    def test_history_for_legacy_thread_but_not_header_only_subagent(self):
        for source in ("vscode", "subagent"):
            tid = str(uuid.uuid4())
            key, _ = self.session(
                event("user_message", message="Example"),
                tid=tid,
                source=None,
                meta=event(
                    "session_meta", id=tid, source=source, originator="Codex Desktop"
                ),
            )
            request = dict(root=key.split("/")[0], id=tid)
            if source == "subagent":
                with self.assertRaises(monitor.Refused):
                    monitor.history_page(request)
            else:
                self.assertEqual(monitor.history_page(request)["total"], 1)
                main = key
        self.assert_client_channels({main: "app"})

    def test_ide_parent_with_no_usage_still_attributes_its_agent(self):
        parent = str(uuid.uuid4())
        key, _ = self.session(
            tid=parent,
            source="vscode",
            meta=event(
                "session_meta", id=parent, source="vscode", originator="codex_vscode"
            ),
        )
        spawned = {"subagent": {"thread_spawn": {"parent_thread_id": parent}}}
        self.session(counter(75, 75), source=json.dumps(spawned))
        report = self.assert_client_channels({key: "ide"})
        self.assertIsNone(report["rows"][key]["total"])
        ide = report["channels"]["ide"]
        self.assertEqual((ide["sessions"], ide["agents"], ide["missing"]), (2, 1, 1))
        self.assertEqual(ide["summary"]["day"]["agent"], 75)
        self.assertEqual(ide["trend"]["7d"][-1]["total"], 75)
        self.assertEqual(ide["trend"], report["trend"])

    def test_database_origin_survives_bare_vscode_header_or_missing_log(self):
        tid = str(uuid.uuid4())
        app, _ = self.session(
            counter(55, 55),
            tid=tid,
            source="vscode",
            meta=event("session_meta", id=tid, source="vscode"),
        )
        ide, path = self.session(source="vscode", db_total=1200)
        path.unlink()
        batch, _ = self.session(source="exec")
        cli, _ = self.session(source="cli")
        report = self.assert_client_channels(
            {app: "app", ide: "ide", batch: "cli", cli: "cli"},
            {app: "Codex Desktop", ide: "codex_vscode"},
        )
        self.assertEqual(report["rows"][ide]["total"]["total"], 1200)
        self.assertEqual(report["channels"]["ide"]["summary"]["day"]["total"], 0)
        self.assertEqual(report["channels"]["app"]["summary"]["day"]["total"], 55)

    def test_untrusted_header_never_supplies_client_or_usage(self):
        wrong, _ = self.session(
            counter(100, 100),
            source="vscode",
            meta=event(
                "session_meta", id=str(uuid.uuid4()), originator="Codex Desktop"
            ),
        )
        broken, path = self.session(source="vscode")
        path.write_bytes(b'{"type":"session_meta","payload":\n')
        tid = str(uuid.uuid4())
        outside, _ = self.session(
            counter(200, 200),
            tid=tid,
            source="vscode",
            folder="outside",
            meta=event("session_meta", id=tid, originator="codex_vscode"),
        )
        report = self.assert_client_channels(
            {wrong: "other", broken: "other", outside: "other"}
        )
        self.assertEqual(report["channels"]["other"]["missing"], 3)
        self.assertEqual(report["summary"]["day"]["total"], 0)

    def test_channels_legacy_desktop_exec_and_unidentified_sessions(self):
        app = str(uuid.uuid4())
        key, path = self.session(
            counter(40, 40),
            tid=app,
            source="vscode",
            archived=True,
            meta=event(
                "session_meta", id=app, source="vscode", originator="Codex Desktop"
            ),
        )
        Path(str(path) + ".zst").write_bytes(
            zstandard.ZstdCompressor().compress(path.read_bytes())
        )
        path.unlink()
        self.session(counter(30, 30), source="exec")
        self.session(counter(20, 20), source="cli")
        self.session(counter(10, 10), source="vscode")
        self.session(counter(15, 15), source="unknown")
        report = monitor.usage_snapshot(NOW)
        self.assertEqual(report["rows"][key]["channel"], "app")
        self.assertEqual(report["summary"]["day"]["total"], 115)
        for channel, n in (("cli", 50), ("app", 40), ("other", 25)):
            view = report["channels"][channel]
            self.assertEqual(view["archived"], int(channel == "app"))
            self.assertEqual(view["summary"]["day"]["total"], n)
            self.assertEqual(view["trend"]["7d"][-1]["total"], n)
            self.assertEqual(view["trend"]["1"][-1]["total"], n)
        self.assertNotIn("Codex Desktop", json.dumps(report))

    def test_nested_agents_inherit_parent_across_stores_and_ignore_duplicate_ids(self):
        parent, child, grandchild = (str(uuid.uuid4()) for _ in range(3))
        nested = {"subagent": {"thread_spawn": {"parent_thread_id": child}}}
        self.session(counter(30, 30), tid=grandchild, source=json.dumps(nested))
        self.session(
            counter(20, 20),
            tid=child,
            source="subagent",
            archived=True,
            meta=event(
                "session_meta",
                age=30,
                id=child,
                source="subagent",
                originator="codex-tui",
                parent_thread_id=parent,
            ),
        )
        self.session(counter(10, 10), tid=parent, source="cli")
        self.session(counter(50, 50), tid=parent, source="desktop", home="two")
        report = monitor.usage_snapshot(NOW)
        app = report["channels"]["app"]
        self.assertEqual((app["sessions"], app["agents"], app["archived"]), (3, 2, 1))
        self.assertEqual(report["channels"]["cli"]["sessions"], 0)
        self.assertEqual(app["summary"]["day"]["total"], 100)
        self.assertEqual(app["summary"]["day"]["agent"], 50)
        self.assertEqual(app["trend"], report["trend"])
        self.assertEqual(len(report["rows"]), 2)

    def test_channel_missing_coverage_and_database_origin_fallback(self):
        key, path = self.session(db_total=1250, source="vscode")
        path.unlink()
        with closing(sqlite3.connect(self.base / "one" / "state_1.sqlite")) as db:
            db.execute("alter table threads add column originator text")
            db.execute("update threads set originator = 'Codex Desktop'")
            db.commit()
        self.session(counter(100, 100), home="two")
        result = monitor.usage_snapshot(NOW)
        self.assertEqual(result["rows"][key]["channel"], "app")
        self.assertEqual(result["rows"][key]["total"]["total"], 1250)
        self.assertEqual(result["channels"]["app"]["missing"], 1)
        self.assertEqual(result["channels"]["app"]["summary"]["day"]["total"], 0)
        self.assertEqual(result["channels"]["cli"]["missing"], 0)

    def test_orphaned_and_cyclic_agents_are_bounded(self):
        records = {
            name: monitor.usage.origin("subagent", "codex-tui", parent)
            for name, parent in (("a", "b"), ("b", "a"), ("c", "a"), ("d", "absent"))
        }
        self.assertEqual(
            monitor.usage.resolve_channels(records),
            dict(a="other", b="other", c="other", d="cli"),
        )
        self.assertEqual(monitor.usage.origin("subagent").channel, "other")

    def test_channel_windows_sum_to_overall_and_keep_missing_fields_local(self):
        self.session(counter(90, 90, 20 * DAY), counter(110, 20))
        self.session(counter(50, 50, 3 * DAY), source="app")
        self.session(
            event("token_count", info={"total_token_usage": {"total_tokens": 9}}),
            source="unknown",
        )
        report = monitor.usage_snapshot(NOW)
        views = list(report["channels"].values())
        for name, summary in report["summary"].items():
            self.assertEqual(
                sum(v["summary"][name]["total"] for v in views), summary["total"]
            )
        for period, bars in report["trend"].items():
            for i, b in enumerate(bars):
                self.assertEqual(
                    sum(v["trend"][period][i]["total"] for v in views), b["total"]
                )
        self.assertIsNone(report["summary"]["year"]["input"])
        self.assertEqual(report["channels"]["cli"]["summary"]["year"]["input"], 88)
        self.assertEqual(report["channels"]["app"]["summary"]["year"]["input"], 40)

    def test_trend_boundaries_and_empty_columns(self):
        # Include exact endpoints, an event just inside each range and future data.
        self.session(
            *(
                counter(10 * i, 10, age)
                for i, age in enumerate(
                    [DAY, DAY - 0.5, 21600, 21599, 3600, 3599, 100, 99, 0, -1], 1
                )
            )
        )
        report = monitor.usage_snapshot(NOW)
        trend = report["trend"]
        self.assertEqual(set(trend), {"15m", "1", "6", "24", "7d"})
        for hours, expected in (("1", 40), ("6", 60), ("24", 80)):
            bars = trend[hours]
            self.assertEqual(len(bars), 36)
            self.assertEqual(sum(b["total"] for b in bars), expected)
            self.assertEqual(bars[0]["total"], 10)
        self.assertEqual([b["total"] for b in trend["1"][-3:]], [0, 10, 20])
        self.assertFalse(
            any(
                b["total"] for b in monitor.usage_snapshot(NOW + DAY + 1)["trend"]["24"]
            )
        )

    def test_live_window_and_latest_event_follow_incremental_updates(self):
        _, path = self.session(
            counter(5, 5, 900), counter(15, 10, 899), counter(35, 20, 30),
            counter(75, 40, 1), counter(75, 40), source="app",
        )
        self.session(counter(5, 5, 3), counter(10, 5, -1))
        report = monitor.usage_snapshot(NOW)
        self.assertEqual(report["latest"], {"at": NOW - 1, "total": 40})
        self.assertEqual(report["channels"]["cli"]["latest"], {"at": NOW - 3, "total": 5})
        self.assertIsNone(report["channels"]["ide"]["latest"])
        bars = report["channels"]["app"]["trend"]["15m"]
        self.assertEqual(len(bars), 30)
        self.assertEqual([b["total"] for b in bars], [10] + [0] * 27 + [20, 40])
        with path.open("ab") as f:
            f.write(encode(counter(105, 30, -2)))
        new = monitor.usage_snapshot(NOW + 2)
        self.assertEqual(new["latest"], {"at": NOW + 2, "total": 30})
        self.assertEqual(new["trend"]["15m"][-1]["total"], 80)
        self.assertEqual(new["channels"]["app"]["trend"]["15m"][-1]["total"], 70)

    def test_calendar_week_uses_local_midnights_and_partial_today(self):
        today = datetime(2027, 1, 3)
        now = (today + timedelta(hours=9)).timestamp()
        starts = [(today - timedelta(days=i)).timestamp() for i in range(6, -1, -1)]
        times = [
            starts[0] - 1,
            starts[0],
            starts[1] - 0.25,
            starts[1],
            starts[-1] - 1,
            starts[-1],
            now,
            now + 1,
        ]
        self.session(*(counter(i * 10, 10, NOW - t) for i, t in enumerate(times, 1)))
        self.session(counter(50, 50, NOW - now), source="subagent", archived=True)
        report = monitor.usage_snapshot(now)
        days = report["trend"]["7d"]
        self.assertEqual([b["start"] for b in days], starts)
        self.assertEqual([b["total"] for b in days], [20, 10, 0, 0, 0, 10, 70])
        self.assertEqual(days[-1]["agent"], 50)
        self.assertEqual(report["summary"]["week"]["total"], 120)
        tomorrow = monitor.usage_snapshot((today + timedelta(days=1)).timestamp())
        self.assertEqual(
            [b["total"] for b in tomorrow["trend"]["7d"]], [10, 0, 0, 0, 10, 80, 0]
        )

    def test_trend_matches_day_after_deduplication_with_agents(self):
        tid = str(uuid.uuid4())
        self.session(counter(100, 100, 8000), tid=tid)
        self.session(counter(100, 100, 8000), counter(130, 30), tid=tid, home="two")
        self.session(counter(20, 20), counter(20, 20), source="subagent", archived=True)
        self.session(db_total=300)
        report = monitor.usage_snapshot(NOW)
        bars = report["trend"]["24"]
        for key, n in report["summary"]["day"].items():
            self.assertEqual(sum(b[key] for b in bars), n)
        self.assertEqual(
            bars[-1],
            dict(total=50, input=40, output=10, cached=25, reasoning=5, agent=20),
        )
        self.assertEqual(sum(b["total"] for b in bars), 150)

    def test_append_only_updates_and_window_expiry_without_file_change(self):
        key, path = self.session(counter(70, 70, DAY - 1))
        monitor.usage_snapshot(NOW)
        with path.open("ab") as fp:
            fp.write(encode(counter(100, 30)))
        with patch.object(
            monitor.usage.Series,
            "scan",
            autospec=True,
            side_effect=monitor.usage.Series.scan,
        ) as read:
            updated = monitor.usage_snapshot(NOW)
            later = monitor.usage_snapshot(NOW + 1)
            read.assert_called_once()
            self.assertIs(read.call_args.args[-1], False)
        self.assertEqual(updated["rows"][key]["last"]["total"], 30)
        self.assertEqual(updated["summary"]["day"]["total"], 100)
        self.assertEqual(later["summary"]["day"]["total"], 30)
        self.assertEqual(updated["trend"]["24"][0]["total"], 70)
        self.assertEqual(later["trend"]["24"][0]["total"], 0)
        self.assertEqual(later["trend"]["1"][-1]["total"], 30)

    def test_incomplete_line_repaired_after_append(self):
        key, path = self.session(counter(50, 50))
        line = encode(counter(60, 10))
        with path.open("ab") as fp:
            fp.write(line[:-16])
        self.assertEqual(monitor.usage_snapshot(NOW)["rows"][key]["total"]["total"], 50)
        with path.open("ab") as fp:
            fp.write(line[-16:])
        report = monitor.usage_snapshot(NOW)
        self.assertEqual(report["summary"]["day"]["total"], 60)
        self.assertEqual(report["rows"][key]["last"]["total"], 10)

    def test_archived_multi_frame_zstd_and_duplicate_id_across_stores(self):
        tid = str(uuid.uuid4())
        first, _ = self.session(counter(100, 100), tid=tid)
        second, path = self.session(
            counter(100, 100), tid=tid, home="two", archived=True
        )
        compressor = zstandard.ZstdCompressor()
        Path(str(path) + ".zst").write_bytes(
            compressor.compress(path.read_bytes())
            + compressor.compress(encode(counter(125, 25)))
        )
        path.unlink()
        report = monitor.usage_snapshot(NOW)
        self.assertEqual(report["sessions"], 1)
        self.assertEqual(report["archived"], 1)
        self.assertEqual(report["rows"][first]["total"]["total"], 100)
        self.assertEqual(report["rows"][second]["total"]["total"], 125)
        self.assertEqual(report["summary"]["year"]["total"], 125)

    def test_agent_parent_metadata_and_inherited_events(self):
        parent = str(uuid.uuid4())
        child = str(uuid.uuid4())
        self.session(counter(40, 40, 120), tid=parent)
        header = event("session_meta", age=60, id=child, forked_from_id=parent)
        self.session(
            event("session_meta", age=180, id=parent),
            counter(40, 40, 120),
            counter(55, 15),
            tid=child,
            meta=header,
            source="subagent",
        )
        report = monitor.usage_snapshot(NOW)
        self.assertEqual(
            (report["sessions"], report["agents"], len(report["rows"])), (2, 1, 1)
        )
        self.assertEqual(report["summary"]["day"]["total"], 55)
        self.assertEqual(report["summary"]["day"]["agent"], 15)

    def test_no_usage_and_database_only_lifetime_do_not_inflate_windows(self):
        empty, _ = self.session(event("token_count", info=None))
        db_only, path = self.session(db_total=1200)
        path.unlink()
        report = monitor.usage_snapshot(NOW)
        self.assertEqual(report["missing"], 2)
        self.assertIsNone(report["rows"][empty]["total"])
        fallback = report["rows"][db_only]
        self.assertEqual(fallback["total"]["total"], 1200)
        self.assertIsNone(fallback["last"])
        self.assertIsNone(fallback["at"])
        self.assertTrue(fallback["partial"])
        self.assertTrue(
            all(window["total"] == 0 for window in report["summary"].values())
        )

    def test_unapproved_directory_and_mismatched_metadata_are_not_counted(self):
        self.session(counter(200, 200), folder="outside")
        self.session(
            counter(300, 300), meta=event("session_meta", id=str(uuid.uuid4()))
        )
        self.session(counter(30, 30))
        with patch.object(self.index, "read", wraps=self.index.read) as scan:
            report = monitor.usage_snapshot(NOW)
            self.assertEqual(scan.call_count, 2)
        self.assertEqual(report["missing"], 2)
        self.assertEqual(report["summary"]["year"]["total"], 30)

    def test_lifetime_gap_credits_only_known_recent_call(self):
        key, _ = self.session(counter(200, 25))
        report = monitor.usage_snapshot(NOW)
        self.assertEqual(report["rows"][key]["total"]["total"], 200)
        self.assertEqual(report["summary"]["day"]["total"], 25)
        self.assertEqual(report["partial"], 1)

    def test_zero_snapshot_does_not_replace_last_call(self):
        key, _ = self.session(counter(100, 100, 30), counter(0, 0))
        result = monitor.usage_snapshot(NOW)
        self.assertEqual(result["rows"][key]["last"]["total"], 100)
        self.assertEqual(result["rows"][key]["at"], NOW - 30)
        self.assertEqual(result["summary"]["day"]["total"], 100)

    def test_bad_time_does_not_credit_a_window_or_invent_missing_details(self):
        malformed = counter(90, 90)
        malformed["timestamp"] = "invalid"
        key, _ = self.session(
            malformed,
            event("token_count", info={"total_token_usage": {"total_tokens": 110}}),
        )
        result = monitor.usage_snapshot(NOW)
        self.assertEqual(result["summary"]["day"]["total"], 20)
        self.assertEqual(result["rows"][key]["total"]["total"], 110)
        self.assertIsNone(result["rows"][key]["last"])
        self.assertIsNone(result["summary"]["day"]["input"])
        self.assertIsNone(result["trend"]["6"][-1]["input"])
        self.assertEqual(result["trend"]["6"][-1]["total"], 20)
        self.assertEqual(result["partial"], 1)

    def test_counter_reset_marks_partial_and_counts_new_segment(self):
        key, _ = self.session(counter(200, 200, 4 * DAY), counter(30, 30))
        report = monitor.usage_snapshot(NOW)
        self.assertTrue(report["rows"][key]["partial"])
        self.assertEqual(report["summary"]["week"]["total"], 230)
        self.assertEqual(report["summary"]["day"]["total"], 30)


if __name__ == "__main__":
    unittest.main()
