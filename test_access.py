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
                return_value={"now": time.time(), "rows": ["private fixture"]},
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
                "/api/unlock",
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
            ):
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
                self.request("/")[1], (m.ASSETS / "index.html").read_bytes()
            )
            self.assertEqual(self.request("/build_windows.py")[0], 404)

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
