"""Test the HTTP access boundary with a disposable server and synthetic data."""

import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock
from pathlib import Path
from unittest.mock import patch

import monitor as m


class AccessTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.server = m.LocalMonitor((m.HOST, 0), m.Handler)
        self.addCleanup(self.server.server_close)
        port = self.server.server_port
        self.server.backups = m.eng.Backups(Path(folder.name) / "settings", port)
        self.enterContext(
            patch.multiple(
                m,
                PORT=port,
                URL=f"http://{m.HOST}:{port}",
                TICKET_DIR=Path(folder.name) / "access",
                last=None,
            )
        )
        self.snapshot = self.enterContext(
            patch.object(
                m,
                "snapshot",
                return_value={
                    "now": time.time(),
                    "rows": [{"name": "private fixture", "status": "done"}],
                },
            )
        )
        self.usage = self.enterContext(
            patch.object(m, "usage_snapshot", return_value={"summary": {}})
        )
        self.manage = self.enterContext(
            patch.object(m, "perform", return_value={"ok": True})
        )
        self.history = self.enterContext(
            patch.object(m, "history_page", return_value={"messages": []})
        )
        thread = threading.Thread(
            target=self.server.serve_forever, args=(0.02,), daemon=True
        )
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.shutdown)

    def request(self, path, body=None, **headers):
        conn = http.client.HTTPConnection(m.HOST, m.PORT, timeout=3)
        try:
            if path not in (
                "/api/settings/validate",
                "/api/update",
                "/api/unlock",
                "/api/activate",
                "/api/attention",
                "/api/memory/optimize",
                "/api/prepare",
                "/api/commit",
                "/api/history",
                "/api/search",
                "/api/export",
                "/api/notifications",
                "/api/power/prepare",
                "/api/power/confirm",
                "/api/power/cancel",
                "/stop",
            ) and not (path == "/api/settings" and body is not None):
                conn.request("GET", path, headers=headers)
            else:
                action = {"/api/history": "history", "/stop": "stop"}.get(
                    path, "manage"
                )
                conn.request(
                    "POST",
                    path,
                    body=(
                        body
                        if body is not None
                        else (b"" if path in ("/api/unlock", "/stop") else b"{}")
                    ),
                    headers={
                        "Origin": m.URL,
                        "X-Monitor": action,
                        "Content-Type": "application/json",
                        **headers,
                    },
                )
            response = conn.getresponse()
            return response.status, response.read(), response.headers
        finally:
            conn.close()

    def unlock(self, code, **headers):
        return self.request("/api/unlock", **{"X-Monitor-Login": code, **headers})

    def test_change_wait_is_private_and_bypasses_status_cache(self):
        auth = {"X-Monitor-Token": self.server.access_token}
        self.assertEqual(self.request("/api/changes")[0], 401)
        self.assertEqual(self.request("/api/changes", **auth)[0], 400)
        before = json.loads(self.request("/api/status", **auth)[1])
        params = dict(auth, **{"X-Monitor-Revision": str(before["activityRevision"])})
        self.server.desktop = Mock()
        self.server.desktop.stop = threading.Event()
        self.server.desktop.settings.return_value = {}
        self.server.activity_changed()
        self.server.desktop.wake.set.assert_called_once()
        code, body, _ = self.request("/api/changes", **params)
        self.assertEqual((code, body), (200, b""))
        after = json.loads(self.request("/api/status", **auth)[1])
        self.assertGreater(after["activityRevision"], before["activityRevision"])
        self.assertGreater(after["scanNumber"], before["scanNumber"])
        self.server.display_status()
        self.assertEqual(self.snapshot.call_count, 2)

    def test_open_file_wakes_watch_and_stops_cleanly(self):
        path = m.TICKET_DIR.parent / "fixture.jsonl"
        path.write_bytes(b"x")
        stat = path.stat()
        files = ((path, (stat.st_mtime_ns, stat.st_size)),)
        with patch.object(m, "watched_files", files), patch.object(m, "stores", return_value={}):
            with path.open("ab") as stream:
                self.server.start_activity_watch()
                stream.write(b"y")
                stream.flush()
                with self.server.activity:
                    self.assertTrue(self.server.activity.wait_for(
                        lambda: self.server.activity_revision > 0, timeout=2))
                self.server.activity_stop.set()
                self.server.activity_thread.join(2)
                self.assertFalse(self.server.activity_thread.is_alive())

    def test_memory_requires_explicit_local_request(self):
        auth = {"X-Monitor-Token": self.server.access_token, "X-Monitor": "memory"}
        route, body = "/api/memory/optimize", b'{"action":"optimize","mode":"deep","targets":[]}'
        with patch.object(self.server.memory, "start", return_value=202) as start:
            self.assertEqual(self.request("/api/memory")[0], 401)
            self.assertEqual(self.request(route, body)[0], 401)
            self.assertEqual(self.request(route, body, Origin="null", **auth)[0], 403)
            for field in ("Content-Type", "X-Monitor"):
                self.assertEqual(self.request(route, body, **{**auth, field: "other"})[0], 403)
            for invalid in (b'{}', b'{', b'{"action":"optimize","path":"other"}', b'[]'):
                self.assertEqual(self.request(route, invalid, **auth)[0], 400)
            self.assertEqual(json.loads(self.request("/api/memory", **auth)[1])["state"], "idle")
            start.assert_not_called()
            self.assertEqual(self.request(route, body, **auth)[0], 202)
            start.assert_called_once_with("deep", [])

    def test_memory_explicit_modes_and_target_validation(self):
        auth = {"X-Monitor-Token": self.server.access_token, "X-Monitor": "memory"}
        route = "/api/memory/optimize"
        self.assertEqual(self.request("/api/memory/candidates")[0], 401)
        with patch.object(self.server.memory, "start", return_value=202) as start:
            def submit(mode, targets):
                return self.request(route, json.dumps(dict(action="optimize",mode=mode,targets=targets)).encode(), **auth)[0]
            token = "a"*24
            self.assertEqual(self.request(route, b'{"action":"optimize"}', **auth)[0], 400)
            for mode, targets in [("other",[]),("light",[token]),("deep",[token]),
                                  ("smart",[]),("smart",[token,token]),("smart",[123]),("smart",["python.exe"])]:
                self.assertEqual(submit(mode,targets),400)
            start.assert_not_called()
            self.assertEqual(submit("light",[]),202)
            self.assertEqual(submit("smart",[token]),202)
            start.assert_called_with("smart",[token])

    def test_memory_optimization_does_not_block_monitoring_or_run_twice(self):
        auth = {"X-Monitor-Token": self.server.access_token, "X-Monitor": "memory"}
        job = self.server.memory
        job.helper = Path(__file__)
        self.enterContext(patch.object(m.mem, "snapshot", return_value={}))
        release, started = threading.Event(), threading.Event()

        def fake_run(*args, **kwargs):
            started.set()
            release.wait(3)
            return Mock(returncode=10)

        def begin():
            return self.request("/api/memory/optimize", b'{"action":"optimize","mode":"deep","targets":[]}', **auth)[0]

        with patch.object(job, "supported", return_value=False):
            self.assertEqual(begin(), 503)
        with patch.object(job, "supported", return_value=True), patch.object(m.subprocess, "run", side_effect=fake_run) as run:
            try:
                self.assertEqual(begin(), 202)
                self.assertTrue(started.wait(1))
                self.assertEqual(begin(), 409)
                self.assertEqual(self.request("/api/status", **auth)[0], 200)
                self.assertEqual(self.request("/api/power", **auth)[0], 200)
                self.assertEqual(job.status()["state"], "running")
            finally:
                release.set()
            for _ in range(100):
                if job.status()["state"] != "running":
                    break
                time.sleep(.01)
            self.assertEqual(job.status()["state"], "cancelled")
            self.assertEqual(begin(), 409)
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0], [str(job.helper), "--request"])

    def test_memory_outcomes_and_measurements(self):
        job = self.server.memory
        self.enterContext(patch.object(m.mem, "snapshot", return_value={}))
        for code, state in [(0,"done"), (11,"denied"), (12,"unsupported"), (14,"busy"),
                            (22,"working"), (23,"modified"), (24,"standby"), (50,"failed")]:
            with self.subTest(code=code), patch.object(m.subprocess, "run", return_value=Mock(returncode=code)), \
                    patch.object(m.time, "sleep"), patch.object(m.psutil, "virtual_memory",
                    side_effect=[Mock(available=300), Mock(available=200)]):
                job.run("deep", [])
                result = job.status()
                self.assertEqual(result["state"], state)
                measured = code in (0,23,24)
                self.assertEqual(result["before"], 300)
                self.assertEqual(result["after"], 200 if measured else None)
                self.assertEqual(result["cooldown"]>5, measured)
        with patch.object(m.subprocess, "run", side_effect=OSError):
            job.run("deep", [])
            self.assertEqual(job.status()["state"], "failed")

    def test_shared_review_survives_stale_preferences_and_rejects_stale_incidents(self):
        auth = {"X-Monitor-Token": self.server.access_token, "X-Monitor": "settings"}
        root, tid = "a"*24, "00000000-1111-2222-3333-444444444444"
        raw = dict(root=root, id=tid, status="failed", archived=False, started=1,
                   activity=2, last=3, events=[], retry=[])
        self.snapshot.return_value["rows"] = [raw]
        marker = "failed/1/2"
        key = root+"/"+tid
        other = root+"/"+tid[:-1]+"5"
        doc = dict(schema=1, settings={}, library=[[key, {"star": True}], [other, {"ack": marker}]])
        before = self.server.backups.save(doc, "")
        self.server.set_language(before)
        change = dict(key=key, marker=marker, ack=True)
        body = json.dumps(change).encode()
        self.assertEqual(self.request("/api/attention", body)[0], 401)
        self.assertEqual(self.request("/api/attention", body, Origin="null", **auth)[0], 403)
        self.assertEqual(self.request("/api/attention", b'{"library":[1]}', **auth)[0], 400)
        for invalid in ({"library": []}, dict(change, ack=1), dict(change, marker="")):
            self.assertEqual(self.request("/api/attention", json.dumps(invalid).encode(), **auth)[0], 400)
        self.assertEqual(self.request("/api/attention", body, **auth)[0], 200)

        def get(language):
            status, data, _ = self.request("/api/status", **auth, **{"X-Monitor-Language": language})
            self.assertEqual(status, 200)
            return json.loads(data)["rows"][0]

        self.assertTrue(get("zh")["acknowledged"])
        self.assertEqual(get("en")["attentionMarker"], marker)
        self.assertNotIn("acknowledged", raw)
        self.assertEqual(self.server.acknowledgements, {key: marker, other: marker})
        doc["settings"]["language"] = "en"
        request = dict(revision=before["revision"], backup=doc)
        def save(**kwargs):
            return self.request("/api/settings", json.dumps(dict(request, **kwargs)).encode(), **auth)[0]
        self.assertEqual(save(replaceReviews=True), 409)
        self.assertEqual(save(preferenceRevision=before["preferenceRevision"]), 200)
        self.assertEqual(save(preferenceRevision=before["preferenceRevision"]), 409)
        self.assertTrue(get("zh")["acknowledged"])
        stale = self.server.backups.state()
        undo = json.dumps(dict(change, ack=False)).encode()
        self.assertEqual(self.request("/api/attention", undo, **auth)[0], 200)
        self.assertFalse(get("en")["acknowledged"])
        self.assertEqual(self.server.backups.state()["backup"], doc)
        self.assertEqual(save(backup=stale["backup"], revision=stale["revision"],
                              preferenceRevision=stale["preferenceRevision"]), 200)
        self.assertFalse(get("zh")["acknowledged"])
        self.assertEqual(self.request("/api/attention", body, **auth)[0], 200)
        raw["activity"] = 4
        self.assertFalse(get("zh")["acknowledged"])
        for payload in (body, undo):
            self.assertEqual(self.request("/api/attention", payload, **auth)[0], 409)
        self.assertEqual(save(revision=self.server.backups.state()["revision"], replaceReviews=True), 200)
        self.assertEqual(self.server.acknowledgements, {other: marker})

    def test_settings_require_auth_origin_and_explicit_update(self):
        auth = {"X-Monitor-Token": self.server.access_token, "X-Monitor": "settings"}
        doc = {"schema": 1, "settings": {"language": "en"}, "library": []}
        body = json.dumps({"backup": doc, "revision": ""}).encode()
        with patch.object(m.eng, "latest", return_value={"newer": False}) as latest:
            for path in (
                "/api/settings",
                "/api/diagnostics",
                "/api/settings/validate",
                "/api/update",
            ):
                self.assertEqual(self.request(path)[0], 401)
            self.assertEqual(
                self.request("/api/settings", body, Origin="null", **auth)[0], 403
            )
            self.assertEqual(
                self.request("/api/settings", body, **{**auth, "X-Monitor": "manage"})[
                    0
                ],
                403,
            )
            self.assertEqual(self.request("/api/settings", body, **auth)[0], 200)
            self.assertEqual(self.request("/api/settings", body, **auth)[0], 409)
            self.assertEqual(self.server.language, "en")
            state = json.loads(self.request("/api/settings", **auth)[1])
            self.assertEqual(state["backup"], doc)
            self.assertEqual(
                self.request("/api/settings/validate", b'{"schema":0}', **auth)[0], 400
            )
            self.assertEqual(
                self.request("/api/update", b'{"url":"bad"}', **auth)[0], 400
            )
            latest.assert_not_called()
            self.assertEqual(self.request("/api/update", b"{}", **auth)[0], 200)
            latest.assert_called_once()
            report = self.request("/api/diagnostics", **auth)
            self.assertEqual(report[0], 200)
            self.assertNotIn(b"private fixture", report[1])

    def test_localized_page_does_not_change_authorization(self):
        page = self.request("/en/")[1]
        self.assertIn(b'lang="en-US"', page)
        self.assertIn(b"/en/app.js", page)
        self.assertIn(b"Settings & maintenance", page)
        self.assertNotIn(self.server.access_token.encode(), page)
        self.assertEqual(self.request("/en/api/status")[0], 404)
        self.assertEqual(
            self.request("/api/status", **{"X-Monitor-Language": "en"})[0], 401
        )
        self.assertIn(b"Local sessions", self.request("/en/app.js")[1])

    def test_search_and_export_require_history_access(self):
        auth = {"X-Monitor-Token": self.server.access_token, "X-Monitor": "history"}
        with patch.object(m, "search_history", return_value={"matches": []}) as scan:
            for path in ("/api/search", "/api/export"):
                self.assertEqual(self.request(path)[0], 401)
                self.assertEqual(self.request(path, Origin="null", **auth)[0], 403)
                self.assertEqual(
                    self.request(path, **{**auth, "X-Monitor": "manage"})[0], 403
                )
                self.assertEqual(self.request(path, b'{"query":[]}', **auth)[0], 400)
                self.assertEqual(self.request(path, **auth)[0], 200)
            scan.assert_called_once_with({})
            self.history.assert_called_once_with({}, export=True)
            self.manage.assert_not_called()

    def test_search_stream_is_authorized_uncached_and_framed(self):
        auth = {
            "X-Monitor-Token": self.server.access_token,
            "X-Monitor": "history",
            "Accept": "application/x-ndjson",
        }
        path = "/api/search"
        self.assertEqual(self.request(path, Accept=auth["Accept"])[0], 401)
        self.assertEqual(self.request(path, Origin="null", **auth)[0], 403)
        self.assertEqual(self.request(path, b'{"query":""}', **auth)[0], 409)
        with patch.object(m, "stores", return_value={}):
            status, body, headers = self.request(path, b'{"query":"find"}', **auth)
        self.assertEqual(status, 200)
        self.assertEqual(headers.get_content_type(), "application/x-ndjson")
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        parts = [json.loads(line) for line in body.splitlines()]
        self.assertEqual([p["done"] for p in parts], [False, True])
        self.assertEqual(parts[-1]["total"], 0)
        self.assertNotIn(b"find", body)

    def test_shutdown_requires_auth_and_two_separate_steps(self):
        base = "/api/power"
        self.server.desktop = Mock(visible=True)
        self.server.power.inspect = Mock(
            return_value=({"local"}, {"1": ("waiting", 1)})
        )
        self.server.power.execute = Mock()
        auth = {"X-Monitor-Token": self.server.access_token, "X-Monitor": "power"}
        self.assertEqual(self.request(base)[0], 401)
        for action in ("prepare", "confirm", "cancel"):
            url = base + "/" + action
            self.assertEqual(self.request(url)[0], 401)
            self.assertEqual(self.request(url, Origin="null", **auth)[0], 403)
            self.assertEqual(
                self.request(url, **{**auth, "X-Monitor": "manage"})[0], 403
            )
        self.assertEqual(self.request(base + "/confirm", b"{}", **auth)[0], 400)
        self.assertEqual(
            self.request(base + "/confirm", b'{"token":"bad"}', **auth)[0], 409
        )
        for request, expected in ((b'{"force":true}', 400), (b'{"grace":0}', 409)):
            self.assertEqual(
                self.request(base + "/prepare", request, **auth)[0], expected
            )
        code, body, _ = self.request(base + "/prepare", b'{"grace":120}', **auth)
        self.assertEqual(code, 200)
        self.assertFalse(json.loads(self.request(base, **auth)[1])["enabled"])
        changed = json.dumps({"token": json.loads(body)["token"], "grace": 30}).encode()
        self.assertEqual(self.request(base + "/confirm", changed, **auth)[0], 400)
        payload = json.dumps({"token": json.loads(body)["token"]}).encode()
        self.assertEqual(self.request(base + "/confirm", payload, **auth)[0], 200)
        self.assertEqual(self.server.power.status()["options"]["grace"], 120)
        self.assertTrue(json.loads(self.request(base, **auth)[1])["enabled"])
        self.assertEqual(self.request(base + "/confirm", payload, **auth)[0], 409)
        self.assertEqual(self.request(base + "/cancel", **auth)[0], 200)
        self.assertFalse(self.server.power.status()["enabled"])
        self.server.power.execute.assert_not_called()

    def test_background_notification_access_and_cache(self):
        route = "/api/notifications"
        desk = m.tray.Desktop(m.ASSETS, m.TICKET_DIR / "muted", None, None, None)
        self.server.desktop = desk
        auth = {"X-Monitor-Token": self.server.access_token}
        self.assertEqual(self.request(route, b"off")[0], 401)
        self.assertEqual(self.request(route, b"off", **auth)[0], 403)
        headers = {**auth, "X-Monitor": "notifications"}
        self.assertEqual(self.request(route, b"off", Origin="null", **headers)[0], 403)
        self.assertEqual(self.request(route, b"off", **headers)[0], 503)
        desk.visible = True
        self.assertEqual(self.request(route, b"bad", **headers)[0], 400)
        self.assertTrue(
            json.loads(self.request("/api/status", **auth)[1])["tray"]["enabled"]
        )
        self.assertEqual(self.request(route, b"off", **headers)[0], 200)
        self.assertFalse(
            json.loads(self.request("/api/status", **auth)[1])["tray"]["enabled"]
        )
        self.snapshot.assert_called_once()
        self.assertEqual(self.request(route, b"on", **headers)[0], 200)
        self.assertTrue(desk.enabled)

    def test_public_brand_assets(self):
        page = self.request("/")[1]
        for url, filename, mime, signature in [
            ("/codex-monitor.png", "codex-monitor.png", "image/png", b"\x89PNG"),
            ("/favicon.ico", "codex-monitor.ico", "image/x-icon", b"\x00\x00\x01\x00"),
        ]:
            with self.subTest(url=url):
                self.assertIn(url.encode(), page)
                status, data, headers = self.request(url)
                self.assertEqual(status, 200)
                self.assertEqual(headers["Content-Type"], mime)
                self.assertTrue(data.startswith(signature))
                self.assertEqual(data, (m.BASE / filename).read_bytes())
                self.assertEqual(self.request(url, Host="invalid")[0], 403)
        for url in ("/homes.json", "/projects.json", "/monitor.py", "/README.md"):
            self.assertEqual(self.request(url)[0], 404)
        self.snapshot.assert_not_called()

    def test_native_activation_needs_one_use_ticket(self):
        self.server.shell = Mock()
        self.assertEqual(self.request("/api/activate", b"")[0], 401)
        ticket = m.issue_ticket()
        headers = {"X-Monitor-Login": ticket}
        self.assertEqual(self.request("/api/activate", b"", **headers)[0], 200)
        self.server.shell.open.assert_called_once_with()
        self.assertEqual(self.request("/api/activate", b"", **headers)[0], 401)
        self.assertEqual(self.unlock(ticket)[0], 401)

    def test_portable_launch_reuses_local_service_and_opens_authorized_page(self):
        with patch.object(m.webbrowser, "open", return_value=True) as browser:
            m.main(["--check"])
            m.main(["--silent", "--port", str(m.PORT)])
            browser.assert_not_called()
            m.main(["--port", str(m.PORT)])
            browser.assert_called_once()
            link = browser.call_args.args[0]
            self.assertTrue(link.startswith(m.URL + "/#login="))
            ticket = link.split("#login=")[1]
            self.assertEqual(self.unlock(ticket)[0], 200)
            self.assertEqual(self.unlock(ticket)[0], 401)

    @unittest.skipUnless(os.name == "nt", "Windows tray")
    def test_tray_reuses_open_page_and_reopens_after_close(self):
        with patch.object(m, "launch_browser") as launch, patch.object(
            m.tray, "focus_panel", side_effect=[True, True, False]
        ) as focus:
            self.server.open_panel()
            self.server.open_panel()
            launch.assert_called_once()
            focus.assert_not_called()
            # A locked tab should not be eligible for reuse.
            self.assertEqual(self.request("/api/status")[0], 401)
            self.assertFalse(self.server.panel_seen.is_set())
            auth = {"X-Monitor-Token": self.server.access_token}
            self.assertEqual(self.request("/api/status", **auth)[0], 200)
            self.server.open_panel()
            self.server.open_panel()
            launch.assert_called_once()
            focus.assert_called_with(f"Codex Monitor · 本地会话 ({m.PORT})")
            self.server.open_panel()
            self.server.open_panel()
            self.assertEqual(launch.call_count, 2)

    def test_browser_start_timeout_and_failed_launch_allow_retry(self):
        with patch.object(
            m, "launch_browser", side_effect=[OSError, None, None]
        ) as launch:
            with self.assertRaises(OSError):
                self.server.open_panel()
            self.server.open_panel()
            self.server.open_panel()
            self.assertEqual(launch.call_count, 2)
            self.server.opening_until = 0
            self.server.open_panel()
            self.assertEqual(launch.call_count, 3)

    def test_licenses_use_bundled_assets_only(self):
        with patch.object(m, "BASE", m.TICKET_DIR):
            status, body, _ = self.request("/LICENSES.txt")
            self.assertEqual(status, 200)
            self.assertIn(b"MIT License", body)
            self.assertEqual(
                self.request("/")[1], (m.ASSETS / "ui" / "index.html").read_bytes()
            )
            self.assertEqual(self.request("/scripts/build_windows.py")[0], 404)

    def test_public_pages_and_locked_endpoints(self):
        self.assertEqual(self.request("/health")[:2], (200, m.HEALTH))
        status, body, headers = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn(b"<main hidden>", body)
        self.assertNotIn(self.server.access_token.encode(), body)
        self.assertNotIn(b"private fixture", body)
        self.assertEqual(headers["Cache-Control"], "no-store")
        for path in [
            "/api/status",
            "/api/usage",
            "/api/prepare",
            "/api/commit",
            "/api/history",
            "/stop",
        ]:
            with self.subTest(path=path):
                for token in ("", "bad"):
                    headers = {"X-Monitor-Token": token} if token else {}
                    self.assertEqual(self.request(path, **headers)[0], 401)
        self.snapshot.assert_not_called()
        self.usage.assert_not_called()
        self.manage.assert_not_called()
        self.history.assert_not_called()

    def test_one_use_login_and_revocation(self):
        ticket = m.issue_ticket()
        (marker,) = m.TICKET_DIR.iterdir()
        self.assertNotIn(ticket, marker.name)
        self.assertEqual(marker.read_bytes(), b"")
        status, body, headers = self.unlock(ticket)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertFalse(marker.exists())
        self.assertEqual(self.unlock(ticket)[0], 401)
        auth = {"X-Monitor-Token": json.loads(body)["token"]}
        status, body, _ = self.request("/api/status", **auth)
        self.assertEqual(status, 200)
        self.assertIn(b"private fixture", body)
        code, data, headers = self.request("/api/usage", **auth)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(data), {"summary": {}})
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.usage.assert_called_once()
        for path in ["/api/history", "/api/prepare", "/api/commit"]:
            self.assertEqual(self.request(path, **auth)[0], 200)
        self.assertEqual(self.manage.call_count, 2)
        self.history.assert_called_once()
        self.server.access_token = "rotated"
        self.assertEqual(self.request("/api/status", **auth)[0], 401)

    def test_expired_invalid_and_pre_start_tickets(self):
        self.assertEqual(self.unlock("invalid")[0], 401)
        ticket = m.issue_ticket()
        (marker,) = m.TICKET_DIR.iterdir()
        expired = time.time() - m.TICKET_SECONDS - 3
        os.utime(marker, (expired, expired))
        self.server.started = expired - 1
        self.assertEqual(self.unlock(ticket)[0], 401)
        ticket = m.issue_ticket()
        self.server.started = time.time() + 3
        self.assertEqual(self.unlock(ticket)[0], 401)

    def test_origin_and_request_guards_still_apply(self):
        ticket = m.issue_ticket()
        self.assertEqual(self.unlock(ticket, Origin="null")[0], 403)
        self.assertEqual(
            self.unlock(ticket, **{"Sec-Fetch-Site": "cross-site"})[0], 403
        )
        auth = {"X-Monitor-Token": json.loads(self.unlock(ticket)[1])["token"]}
        self.assertEqual(self.request("/api/status", Host="invalid", **auth)[0], 403)
        self.assertEqual(self.request("/api/commit", Origin="null", **auth)[0], 403)
        self.assertEqual(
            self.request("/api/history", **auth, **{"X-Monitor": "manage"})[0], 403
        )
        self.assertEqual(
            self.request("/stop", **auth, **{"X-Monitor": "manage"})[0], 403
        )
        self.manage.assert_not_called()
        self.history.assert_not_called()
        self.assertEqual(self.request("/stop", **auth)[0], 200)


if __name__ == "__main__":
    unittest.main()
