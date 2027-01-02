"""Windows notification area and privacy-preserving session alerts."""

from collections import Counter
import os
from pathlib import Path
import subprocess
import threading
import time

import psutil

BADGES = ("running", "attention", "failed")
ACTIVE = {"busy", "recent", "retry", "quiet", "tool", "waiting"}
ATTENTION = {"retry", "quiet", "failed", "waiting"}
LABELS = {
    "done": "本轮完成",
    "stop": "已中断",
    "failed": "请求异常",
    "retry": "正在重试",
    "quiet": "长时间无更新",
    "waiting": "等待用户",
}


def attention_marker(row):
    """Match the marker format used by existing dashboard libraries."""
    status = row["status"]
    started = row.get("started") or 0
    events = row.get("events") or ()
    at = row.get("activity") or (events and events[0][0]) or row["last"]
    if status == "waiting":
        at = row.get("pendingSince") or at
    elif status == "retry" and row["retry"]:
        retries = row["retry"]
        i = len(retries) - 1
        while (i and retries[i][0] - retries[i - 1][0] <= 180
               and retries[i - 1][0] >= started):
            i -= 1
        at = retries[i][0]

    def stamp(value):
        return str(int(value)) if int(value) == value else str(value)

    return f"{status}/{stamp(started)}/{stamp(at)}"


def for_display(snapshot, acknowledgements):
    """Decorate only UI rows. Never change raw activity or shutdown checks."""
    rows = []
    for row in snapshot["rows"]:
        if row["status"] in ATTENTION and not row["archived"]:
            marker = attention_marker(row)
            key = row["root"] + "/" + row["id"]
            row = dict(row, attentionMarker=marker,
                       acknowledged=acknowledgements.get(key) == marker)
        rows.append(row)
    return dict(snapshot, rows=rows)


class Changes:
    """Retain only status markers, never session names, paths or messages."""

    def __init__(self):
        self.previous = {}
        self.since = None
        self.cooldown = {}
        self.outages = {}

    def update(self, snapshot):
        rows = [r for r in snapshot["rows"] if not r["archived"]]
        counts = Counter(r["status"] for r in rows)
        active = sum(counts[s] for s in ACTIVE)
        alerts_by_status = Counter(r["status"] for r in rows
                                   if r["status"] in ATTENTION and not r.get("acknowledged"))
        attention = sum(alerts_by_status.values())
        badge = (
            "failed"
            if alerts_by_status["failed"]
            else "attention" if attention else "running" if active else "idle"
        )
        summary = f"进行中 {active} · 需关注 {attention}"
        current = {}
        alerts = Counter()
        now = snapshot["now"]
        self.cooldown = {k: v for k, v in self.cooldown.items() if v > now}
        for row in rows:
            key = row["root"], row["id"]
            status = row["status"]
            event = row["events"][0] if row["events"] else (0, "")
            stamp = (
                max(row["failed"] or 0, event[0]) if status == "failed" else event[0]
            )
            if status == "retry" and row["retry"]:
                stamp = row["retry"][-1][0]
            if status == "waiting":
                stamp = row.get("activity") or stamp
            current[key] = status, stamp
            if self.since is None or status not in LABELS:
                continue
            old, before = self.previous.get(key, (None, 0))
            # A short turn can start and finish between two polls.
            fresh = stamp > before and stamp >= self.since
            if status == "quiet":
                if old not in ACTIVE or old == status:
                    continue
            elif status in ("retry", "waiting"):
                if old == status or not fresh:
                    continue
            elif not fresh and not (old in ACTIVE and stamp and stamp >= before):
                continue
            if status in ATTENTION:
                if (key, status) in self.cooldown:
                    continue
                self.cooldown[key, status] = now + 120
            client = row["client"] if row["client"] in ("App", "CLI", "IDE") else "其他"
            alerts[client, LABELS[status]] += 1
        recovered = 0
        for provider in snapshot.get("network", []):
            if not provider["episodes"]:
                continue
            latest = provider["episodes"][0]
            name = provider["provider"]
            if latest["recovered"]:
                if self.outages.pop(name, None) == latest["start"]:
                    recovered += 1
            elif provider["state"] == "波动":
                self.outages[name] = latest["start"]
        if recovered:
            alerts["网络", "服务恢复"] += recovered
        self.previous = current
        self.since = now
        parts = [
            f"{client} · {label}" + (f" × {n}" if n > 1 else "")
            for (client, label), n in alerts.items()
        ]
        return badge, summary, "\n".join(parts)


# Use Windows UI Automation only when the panel is behind another tab.
# Restrict the search to browser tab strips. No page content, URLs, or
# keystrokes are needed. Chrome adds a localized memory label to tab names.
SELECT_TAB = """
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$element = [System.Windows.Automation.AutomationElement]
$type = [System.Windows.Automation.ControlType]
$scope = [System.Windows.Automation.TreeScope]::Descendants
$strip = New-Object System.Windows.Automation.PropertyCondition $element::ControlTypeProperty,$type::Tab
$item = New-Object System.Windows.Automation.PropertyCondition $element::ControlTypeProperty,$type::TabItem
foreach ($handle in $env:MONITOR_WINDOWS.Split(',')) {
    try {
        $window = $element::FromHandle([intptr][long]$handle)
        $tabs = $window.FindFirst($scope, $strip)
        if (!$tabs) { continue }
        foreach ($tab in $tabs.FindAll($scope, $item)) {
            $name = $tab.Current.Name
            if ($name -eq $env:MONITOR_TITLE -or $name.StartsWith($env:MONITOR_TITLE + ' - ')) {
                $tab.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
                Write-Output $handle
                exit 0
            }
        }
    } catch { continue }
}
"""


def select_tab(windows, title):
    shell = (
        Path(os.environ["SystemRoot"])
        / "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    try:
        result = subprocess.run(
            [str(shell), "-NoProfile", "-NonInteractive", "-Command", SELECT_TAB],
            env={
                **os.environ,
                "MONITOR_WINDOWS": ",".join(map(str, windows)),
                "MONITOR_TITLE": title,
            },
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=5,
            check=True,
        )
        handle = int(result.stdout.strip())
        return handle if handle in windows else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def focus_panel(title):
    """Restore a selected panel directly, or select its background tab first."""
    windows = []
    selected = []
    text = ctypes.create_unicode_buffer(256)

    @EnumProc
    def visit(hwnd, _):
        if not visible(hwnd):
            return True
        class_name(hwnd, text, len(text))
        if text.value not in ("Chrome_WidgetWin_1", "MozillaWindowClass"):
            return True
        if not window_text(hwnd, text, len(text)):
            return True
        pid = w.DWORD()
        window_pid(hwnd, ctypes.byref(pid))
        try:
            browser = psutil.Process(pid.value).name().lower()
        except psutil.Error:
            return True
        if browser not in (
            "chrome.exe",
            "msedge.exe",
            "firefox.exe",
            "brave.exe",
            "vivaldi.exe",
            "opera.exe",
        ):
            return True
        if text.value == title or text.value.startswith(title + " - "):
            selected.append(hwnd)
            return False
        windows.append(hwnd)
        return True

    enum_windows(visit, 0)
    if not windows and not selected:
        return False
    hwnd = selected[0] if selected else select_tab(windows, title)
    if not hwnd or not visible(hwnd):
        return False
    if minimized(hwnd):
        show_window(hwnd, 9)  # SW_RESTORE
    foreground(hwnd)
    # A Windows focus restriction should not cause a duplicate tab.
    return True


class Desktop:
    def __init__(self, assets, preference, read_status, open_panel, shutdown):
        self.assets = assets
        self.preference = preference
        self.read_status = read_status
        self.open_panel = open_panel
        self.shutdown = shutdown
        self.power = None
        self.shell = None
        self.ready = threading.Event()
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.guard = threading.Lock()
        self.visible = False
        self.window = None
        self.badge = "idle"
        self.summary = "正在读取会话…"
        self.enabled = not preference.exists()
        self.banner_flag = preference.with_name("banner-" + preference.name.removeprefix("muted-"))
        self.use_banner = self.banner_flag.exists()
        self.test_lock = threading.Lock()
        self.testing = None
        self.translate = lambda value: value
        self.last_open = 0
        self.opening = threading.Lock()
        self.thread = threading.Thread(target=self.run, name="tray", daemon=True)

    def settings(self):
        return {"available": self.visible, "enabled": self.enabled}

    def set_enabled(self, enabled):
        # The flag's presence means muted. Never store session data or secrets.
        with self.guard:
            if enabled:
                self.preference.unlink(missing_ok=True)
            else:
                self.preference.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                self.preference.touch(exist_ok=True)
            self.enabled = enabled
            return self.settings()

    def start(self):
        self.thread.start()
        self.ready.wait(3)

    def close(self):
        self.stop.set()
        self.wake.set()
        if self.window:
            post(self.window, WM_CLOSE, 0, 0)
        self.thread.join(3)

    def watch(self):
        changes = Changes()
        while not self.stop.is_set():
            delay = 5
            try:
                snapshot = self.read_status()
                if self.shell:
                    self.shell.update(snapshot)
                badge, summary, message = changes.update(snapshot)
                delay = snapshot.get("refreshSeconds", 5)
            except Exception:
                badge, summary, message = "attention", "暂时无法读取状态", ""
            if self.stop.is_set():
                break
            changed = (badge, summary) != (self.badge, self.summary)
            self.badge, self.summary = badge, summary
            if changed or not self.visible:
                post(self.window, REFRESH, 0, 0)
            if message and self.enabled and self.visible:
                self.task_notice(message)
            self.wake.wait(delay)
            self.wake.clear()

    def task_notice(self, message):
        if self.use_banner and self.shell:
            if self.shell.notice(self.translate(message)):
                return
        self.balloon("Codex Monitor", message)

    def test_notification(self):
        # Shell_NotifyIcon can accept a request then immediately expire it.
        # Never wait for callbacks on the thread that pumps the tray messages.
        if not self.test_lock.acquire(blocking=False):
            return
        try:
            if self.use_banner and self.shell:
                text = "Monitor 横幅测试。任务提醒将显示在这里。"
            else:
                events = []
                self.testing = events
                try:
                    accepted = self.balloon("Codex Monitor · 测试通知", "这是 Windows 系统通知测试。")
                    if accepted and not self.stop.wait(1.2):
                        if any(code in (NIN_BALLOONHIDE, NIN_BALLOONTIMEOUT) for code in events):
                            text = "Windows 通知很快消失。可检查系统通知和勿扰模式，或在托盘勾选“改用 Monitor 横幅”。"
                        elif NIN_BALLOONSHOW in events or NIN_BALLOONUSERCLICK in events:
                            text = "Windows 已返回显示回执。若没看到系统通知，可在托盘勾选“改用 Monitor 横幅”。"
                        else:
                            text = "Windows 已接收请求，尚无显示回执。可在托盘勾选“改用 Monitor 横幅”。"
                    else:
                        text = "Windows 未接受测试通知。可在托盘勾选“改用 Monitor 横幅”。"
                finally:
                    self.testing = None
            if self.stop.is_set():
                return
            if not self.enabled:
                text += " 后台通知当前已关闭。"
            message = self.translate(text)
            if not self.shell or not self.shell.notice(message, test=True):
                user.MessageBoxW(None, message, "Codex Monitor", 0x40 | 0x40000)
        finally:
            self.test_lock.release()

    def icon_data(self, flags):
        data = NotifyIcon()
        data.cbSize = ctypes.sizeof(data)
        data.hWnd = self.window
        data.uID = 1
        data.uFlags = flags
        return data

    def refresh(self):
        data = self.icon_data(NIF_MESSAGE | NIF_ICON | NIF_TIP)
        data.uCallbackMessage = CALLBACK
        data.hIcon = self.icons[self.badge]
        data.szTip = "Codex Monitor\n" + self.translate(self.summary)[:108]
        self.visible = bool(notify(NIM_MODIFY if self.visible else NIM_ADD, data))

    def balloon(self, title, message):
        data = self.icon_data(NIF_INFO)
        data.szInfoTitle = self.translate(title)[:63]
        data.szInfo = self.translate(message)[:255]
        data.dwInfoFlags = 1  # NIIF_INFO
        return bool(notify(NIM_MODIFY, data))

    def open(self):
        # Keep the native message pump responsive during tab selection.
        if time.monotonic() - self.last_open < 0.6 or not self.opening.acquire(False):
            return
        self.last_open = time.monotonic()
        threading.Thread(target=self._open, daemon=True).start()

    def _open(self):
        try:
            self.open_panel()
        except Exception:
            self.balloon("无法打开面板", "请检查默认浏览器和本机目录权限。")
        finally:
            self.opening.release()

    def menu(self):
        point = w.POINT()
        if not user.GetCursorPos(ctypes.byref(point)):
            return
        menu = create_menu()
        if not menu:
            return
        try:
            append(menu, 0, 1, self.translate("打开监控面板"))
            if self.shell:
                append(menu, 8 if self.shell.mini else 0, 6, self.translate("迷你悬浮窗"))
                append(menu, 8 if self.shell.mini_pinned else 0, 9, self.translate("悬浮窗置顶"))
                append(menu, 0, 7, self.translate("在浏览器中打开"))
                append(menu, 8 if self.shell.browser_flag.exists() else 0, 8, self.translate("默认使用浏览器"))
            append(menu, 1, 0, self.translate(self.summary))
            append(menu, 0x800, 0, None)
            append(menu, 8 if self.enabled else 0, 2, self.translate("后台通知"))
            if self.shell:
                append(menu, 8 if self.use_banner else 0, 10, self.translate("改用 Monitor 横幅"))
            append(menu, 0, 3, self.translate("发送测试通知"))
            if self.power and self.power.status()["enabled"]:
                append(menu, 0x800, 0, None)
                append(menu, 0, 5, self.translate("取消自动关机"))
            append(menu, 0x800, 0, None)
            append(menu, 0, 4, self.translate("退出 Codex Monitor"))
            foreground(self.window)
            command = popup(menu, 0x102, point.x, point.y, 0, self.window, None)
            post(self.window, 0, 0, 0)
        finally:
            destroy_menu(menu)
        if command == 1:
            self.open()
        elif command in (6, 9) and self.shell:
            if not self.shell.open("mini" if command == 6 else "mini-pin"):
                self.balloon("Codex Monitor", self.translate("桌面组件不可用"))
        elif command == 7 and self.shell:
            threading.Thread(target=self.shell.browser, daemon=True).start()
        elif command == 8 and self.shell:
            try:
                self.shell.flag(self.shell.browser_flag, not self.shell.browser_flag.exists())
            except OSError:
                self.balloon("Codex Monitor", self.translate("桌面组件不可用"))
        elif command == 2:
            try:
                self.set_enabled(not self.enabled)
            except OSError:
                self.balloon("设置保存失败", "请检查本机应用数据目录权限。")
        elif command == 3:
            threading.Thread(target=self.test_notification, daemon=True).start()
        elif command == 10 and self.shell:
            try:
                self.shell.flag(self.banner_flag, not self.use_banner)
                self.use_banner = not self.use_banner
            except OSError:
                self.balloon("设置保存失败", "请检查本机应用数据目录权限。")
        elif command == 4:
            threading.Thread(target=self.shutdown, daemon=True).start()
        elif command == 5 and self.power:
            self.power.cancel()
            self.balloon("Codex Monitor", "已取消自动关机。")

    def procedure(self, hwnd, msg, wp, lp):
        if msg == CALLBACK:
            events = self.testing
            if events is not None and NIN_BALLOONSHOW <= lp <= NIN_BALLOONUSERCLICK:
                events.append(lp)
            if lp in (WM_LBUTTONUP, NIN_BALLOONUSERCLICK, NIN_KEYSELECT):
                self.open()
            elif lp == WM_RBUTTONUP:
                self.menu()
        elif self.taskbar_created and msg == self.taskbar_created:
            self.visible = False
            self.refresh()
        elif msg == REFRESH:
            self.refresh()
        elif msg == WM_CLOSE:
            user.PostQuitMessage(0)
        else:
            return default_proc(hwnd, msg, wp, lp)
        return 0

    def run(self):
        # The hidden top-level window also receives Explorer's TaskbarCreated.
        instance = module(None)
        name = f"CodexMonitorTray-{os.getpid()}"
        callback = WndProc(self.procedure)
        wc = WindowClass()
        wc.lpfnWndProc, wc.hInstance, wc.lpszClassName = callback, instance, name
        self.taskbar_created = user.RegisterWindowMessageW("TaskbarCreated")
        self.icons = {}
        watcher = None
        try:
            if not register(ctypes.byref(wc)):
                return
            self.window = create_window(
                0, name, "Codex Monitor", 0, 0, 0, 0, 0, None, None, instance, None
            )
            if not self.window:
                return
            size = user.GetSystemMetrics(49)  # SM_CXSMICON
            for key in ("idle", *BADGES):
                filename = "codex-monitor.ico" if key == "idle" else f"tray-{key}.ico"
                icon = load_image(
                    None, str((self.assets / "icons" if key != "idle" and (self.assets / "icons").is_dir() else self.assets) / filename), 1, size, size, 0x10
                )
                if not icon:
                    return
                self.icons[key] = icon
            self.refresh()
            self.ready.set()
            watcher = threading.Thread(target=self.watch, name="status", daemon=True)
            watcher.start()
            msg = w.MSG()
            while (
                not self.stop.is_set()
                and get_message(ctypes.byref(msg), None, 0, 0) > 0
            ):
                user.TranslateMessage(ctypes.byref(msg))
                dispatch(ctypes.byref(msg))
        finally:
            self.stop.set()
            self.wake.set()
            self.ready.set()
            if watcher:
                watcher.join(1)
            if self.window:
                notify(NIM_DELETE, self.icon_data(0))
                destroy_window(self.window)
                self.window = None
            self.visible = False
            for icon in self.icons.values():
                destroy_icon(icon)
            unregister(name, instance)


if os.name == "nt":
    import ctypes
    from ctypes import wintypes as w

    WM_CLOSE, WM_LBUTTONUP, WM_RBUTTONUP = 0x10, 0x202, 0x205
    CALLBACK, REFRESH = 0x8001, 0x8002
    NIN_KEYSELECT, NIN_BALLOONUSERCLICK = 0x401, 0x405
    NIN_BALLOONSHOW, NIN_BALLOONHIDE, NIN_BALLOONTIMEOUT = 0x402, 0x403, 0x404
    NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
    NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 1, 2, 4, 16
    WndProc = ctypes.WINFUNCTYPE(w.LPARAM, w.HWND, w.UINT, w.WPARAM, w.LPARAM)

    class WindowClass(ctypes.Structure):
        _fields_ = [
            ("style", w.UINT),
            ("lpfnWndProc", WndProc),
            ("cbClsExtra", w.INT),
            ("cbWndExtra", w.INT),
            ("hInstance", w.HINSTANCE),
            ("hIcon", w.HICON),
            ("hCursor", w.HANDLE),
            ("hbrBackground", w.HBRUSH),
            ("lpszMenuName", w.LPCWSTR),
            ("lpszClassName", w.LPCWSTR),
        ]

    class NotifyIcon(ctypes.Structure):
        _fields_ = [
            ("cbSize", w.DWORD),
            ("hWnd", w.HWND),
            ("uID", w.UINT),
            ("uFlags", w.UINT),
            ("uCallbackMessage", w.UINT),
            ("hIcon", w.HICON),
            ("szTip", w.WCHAR * 128),
            ("dwState", w.DWORD),
            ("dwStateMask", w.DWORD),
            ("szInfo", w.WCHAR * 256),
            ("uTimeout", w.UINT),
            ("szInfoTitle", w.WCHAR * 64),
            ("dwInfoFlags", w.DWORD),
            ("guidItem", ctypes.c_byte * 16),
            ("hBalloonIcon", w.HICON),
        ]

    # Explicit signatures prevent 64-bit handles and callback results being truncated.
    user = ctypes.WinDLL("user32")

    def bind(name, result, *args, dll=user):
        fn = getattr(dll, name)
        fn.argtypes, fn.restype = args, result
        return fn

    module = bind(
        "GetModuleHandleW", w.HINSTANCE, w.LPCWSTR, dll=ctypes.WinDLL("kernel32")
    )
    notify = bind(
        "Shell_NotifyIconW",
        w.BOOL,
        w.DWORD,
        ctypes.POINTER(NotifyIcon),
        dll=ctypes.WinDLL("shell32"),
    )
    register = bind("RegisterClassW", w.ATOM, ctypes.POINTER(WindowClass))
    unregister = bind("UnregisterClassW", w.BOOL, w.LPCWSTR, w.HINSTANCE)
    create_window = bind(
        "CreateWindowExW",
        w.HWND,
        w.DWORD,
        w.LPCWSTR,
        w.LPCWSTR,
        w.DWORD,
        w.INT,
        w.INT,
        w.INT,
        w.INT,
        w.HWND,
        w.HMENU,
        w.HINSTANCE,
        w.LPVOID,
    )
    destroy_window = bind("DestroyWindow", w.BOOL, w.HWND)
    load_image = bind(
        "LoadImageW", w.HANDLE, w.HINSTANCE, w.LPCWSTR, w.UINT, w.INT, w.INT, w.UINT
    )
    destroy_icon = bind("DestroyIcon", w.BOOL, w.HICON)
    default_proc = bind("DefWindowProcW", w.LPARAM, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    post = bind("PostMessageW", w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    get_message = bind(
        "GetMessageW", w.INT, ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT
    )
    dispatch = bind("DispatchMessageW", w.LPARAM, ctypes.POINTER(w.MSG))
    create_menu = bind("CreatePopupMenu", w.HMENU)
    append = bind("AppendMenuW", w.BOOL, w.HMENU, w.UINT, w.WPARAM, w.LPCWSTR)
    foreground = bind("SetForegroundWindow", w.BOOL, w.HWND)
    EnumProc = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    enum_windows = bind("EnumWindows", w.BOOL, EnumProc, w.LPARAM)
    visible = bind("IsWindowVisible", w.BOOL, w.HWND)
    minimized = bind("IsIconic", w.BOOL, w.HWND)
    show_window = bind("ShowWindowAsync", w.BOOL, w.HWND, w.INT)
    class_name = bind("GetClassNameW", w.INT, w.HWND, w.LPWSTR, w.INT)
    window_text = bind("GetWindowTextW", w.INT, w.HWND, w.LPWSTR, w.INT)
    window_pid = bind(
        "GetWindowThreadProcessId", w.DWORD, w.HWND, ctypes.POINTER(w.DWORD)
    )
    popup = bind(
        "TrackPopupMenu", w.UINT, w.HMENU, w.UINT, w.INT, w.INT, w.INT, w.HWND, w.LPVOID
    )
    destroy_menu = bind("DestroyMenu", w.BOOL, w.HMENU)
