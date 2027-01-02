"""Private, per-monitor WebView2 host. No HTTP bridge to Windows APIs."""
from collections import Counter
import base64
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

ACTIVE = {"busy", "tool", "retry", "waiting", "recent", "quiet"}

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def status_line(data, plan, tokens, done=False):
    rows = [r for r in data["rows"] if not r["archived"]]
    counts = Counter(r["status"] for r in rows)
    latest = max(rows, key=lambda r: r["last"], default={})
    busy = sum(counts[k] for k in ACTIVE)
    alerts = sum(r["status"] in ("waiting", "failed", "retry", "quiet")
                 and not r.get("acknowledged") for r in rows)
    retries = sum(len(r["retry"]) for r in rows)
    state = (
        "retry" if counts["retry"] else
        "wait" if counts["waiting"] or counts["quiet"] else
        "run" if busy else
        "power" if plan["enabled"] else
        "done" if done and latest.get("status") == "done" else
        "fail" if latest.get("status") == "failed" and not latest.get("acknowledged") else "idle"
    )
    seconds = plan.get("seconds")
    timer = str(seconds) if seconds is not None else "on" if plan["enabled"] else "off"
    gpu = data.get("gpu")
    util = f"{gpu[0]}%" if gpu else "-"
    mem = f"{gpu[1]/1024:.1f}/{gpu[2]/1024:.1f}GB" if gpu else "-"
    number = "-" if tokens is None else f"{tokens:,}"
    return f"stats {state} {busy} {alerts} {retries} {number} {util} {mem} {timer}"


class Host:
    def __init__(self, server, folder, assets, ticket, snapshot, usage, browser):
        self.server = server
        self.port = server.server_port
        self.folder = folder
        self.exe = assets / "native" / "CodexMonitor.Desktop.exe"
        self.ticket, self.snapshot, self.usage, self.browser = ticket, snapshot, usage, browser
        self.guard = threading.RLock()
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.child = None
        self.mini = False
        self.mini_pinned = True  # Same default as Mini before the first host starts.
        self.latest = None
        self.latest_lock = threading.Lock()
        self.lifecycle = "closed"
        self.browser_flag = folder / f"browser-{self.port}"
        self.hidden_flag = folder / f"hidden-{self.port}"
        self.run_name = f"CodexMonitor-{self.port}"

    def autostart(self, enable=None):
        import winreg
        args = [sys.executable]
        if not getattr(sys, "frozen", False):
            args = [str(Path(sys.executable).with_name("pythonw.exe")), "-I",
                    str(self.exe.parent.parent / "monitor.py")]
        args.extend(["--port", str(self.port), "--silent"])
        cmd = subprocess.list2cmdline(args)
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as key:
                previous = winreg.QueryValueEx(key, self.run_name)[0]
        except FileNotFoundError:
            previous = None
        if enable is None:
            return previous == cmd
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            if enable:
                winreg.SetValueEx(key, self.run_name, 0, winreg.REG_SZ, cmd)
            elif previous == cmd:
                winreg.DeleteValue(key, self.run_name)
        return enable

    def config(self):
        tray = self.server.desktop
        try:
            startup = self.autostart()
        except OSError:
            startup = False
        self.send(f"config {self.server.language} {int(bool(tray and tray.visible))} {int(startup)}")

    def send(self, line):
        with self.guard:
            p = self.child
            if p is None or p.poll() is not None:
                return False
            try:
                p.stdin.write(line + "\n")
                p.stdin.flush()
                return True
            except (OSError, ValueError):
                return False

    def flag(self, file, enabled):
        if enabled:
            self.folder.mkdir(parents=True, exist_ok=True)
            file.touch(exist_ok=True)
        else:
            file.unlink(missing_ok=True)

    def open(self, action="open"):
        if self.stop.is_set():
            return False
        if action == "open" and self.browser_flag.exists():
            return False
        with self.guard:
            if not self.child or self.child.poll() is not None:
                if not self.exe.is_file():
                    return False
                env = {k: v for k, v in os.environ.items()
                       if not k.upper().startswith("WEBVIEW2_")}
                try:
                    self.child = subprocess.Popen(
                        [str(self.exe), str(self.port)], cwd=self.exe.parent,
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                        text=True, encoding="utf-8", env=env, creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                except OSError:
                    return False
                self.lifecycle = "starting"
                self.mini = False
                for fn in (self.listen, self.metrics):
                    threading.Thread(target=fn, args=(self.child,), daemon=True).start()
            self.config()
            return action == "silent" or self.send(action)

    def notice(self, text, test=False):
        # A single framed command, even for grouped multi-line status alerts.
        encoded = base64.b64encode(text[:512].encode("utf-8")).decode("ascii")
        return self.open("notice " + ("test " if test else "event ") + encoded)

    def alert(self, message):
        if self.server.desktop:
            self.server.desktop.balloon("Codex Monitor", message)

    def listen(self, child):
        try:
            for line in child.stdout:
                if self.stop.is_set() or child is not self.child:
                    break
                action = line.strip()
                try:
                    if action == "login":
                        self.send("ticket " + self.ticket())
                    elif action in ("ready", "loaded", "suspended", "released", "resumed"):
                        self.lifecycle = action
                    elif action in ("mini-pin-on", "mini-pin-off"):
                        self.mini_pinned = action == "mini-pin-on"
                    elif action in ("mini-on", "mini-off"):
                        self.mini = action == "mini-on"
                        self.wake.set()
                    elif action in ("hidden-on", "hidden-off"):
                        self.flag(self.hidden_flag, action == "hidden-on")
                    elif action in ("startup-on", "startup-off"):
                        self.autostart(action == "startup-on")
                        self.config()
                    elif action in ("fallback", "browser"):
                        if action == "fallback":
                            self.lifecycle = "fallback"
                            self.alert("WebView2 不可用，已切换至浏览器。")
                        self.browser()
                    elif action == "open-panel":
                        self.server.desktop.open()
                    elif action == "key-failed":
                        self.alert("快捷键已被占用。")
                    elif action == "exit":
                        threading.Thread(target=self.server.shutdown, daemon=True).start()
                except OSError:
                    self.alert("桌面操作失败，请检查系统设置。")
        finally:
            child.stdout.close()
            if child is self.child and not self.stop.is_set():
                self.mini = False
                if self.lifecycle == "starting":
                    self.browser()
                else:
                    self.alert("窗口已关闭，后台监控仍在运行。")

    def update(self, snapshot):
        # Share the tray's scan, including when the WebView is suspended.
        # A slower HTTP response can arrive after a newer tray update.
        with self.latest_lock:
            if self.latest and snapshot.get("reviewRevision", 0) < self.latest.get("reviewRevision", 0):
                return
            if self.latest and snapshot.get("scanNumber", 0) < self.latest.get("scanNumber", 0):
                return
            self.latest = snapshot
        self.wake.set()

    def metrics(self, child):
        # One on-demand scanner per host. A pending scan never holds the
        # status loop or the outbound pipe, including during a countdown.
        closed = threading.Event()
        request = threading.Event()
        running = threading.Event()
        sample = None

        def scan_usage():
            nonlocal sample
            while request.wait():
                request.clear()
                if closed.is_set() or self.stop.is_set() or self.child is not child or child.poll() is not None:
                    return
                try:
                    sample = self.usage()
                except Exception:
                    sample = None
                finally:
                    running.clear()
                    self.wake.set()

        try:
            self._status_loop(child, lambda: sample, request, running, scan_usage)
        finally:
            closed.set()
            request.set()

    def _status_loop(self, child, token_value, request, running, scan_usage):
        scanner = None
        next_scan = next_usage = finished = 0
        was_busy = False
        last_line = data = previous_shared = None
        while not self.stop.is_set() and self.child is child and child.poll() is None:
            now = time.monotonic()
            try:
                shared = self.latest
                if shared is not previous_shared or now >= next_scan:
                    previous_shared = shared
                    if shared and 0 <= time.time() - shared["now"] < shared.get("refreshSeconds", 5) + 3:
                        data = shared
                    else:
                        data = self.snapshot()
                    next_scan = now + data.get("refreshSeconds", 5)
                    busy = any(r["status"] in ACTIVE
                               for r in data["rows"] if not r["archived"])
                    if was_busy and not busy:
                        finished = now + 30
                    was_busy = busy
                if self.mini and now >= next_usage and not running.is_set():
                    if scanner is None:
                        scanner = threading.Thread(target=scan_usage, name="mini-usage", daemon=True)
                        scanner.start()
                    next_usage = now + data.get("refreshSeconds", 5)
                    running.set()
                    request.set()
                elif not self.mini:
                    next_usage = 0
                plan = self.server.power.status()
                line = status_line(data, plan, token_value() if self.mini else None, now < finished)
            except Exception:
                line = "stats unknown - - - - - - -"
            if line != last_line:
                if not self.send(line):
                    return
                last_line = line
            self.wake.wait(1 if self.mini else 5)
            self.wake.clear()

    def close(self):
        self.stop.set()
        self.wake.set()
        self.send("quit")
        child = self.child
        if child:
            child.stdin.close()
            try:
                child.wait(timeout=4)
            except subprocess.TimeoutExpired:
                child.terminate()
                child.wait(timeout=3)
