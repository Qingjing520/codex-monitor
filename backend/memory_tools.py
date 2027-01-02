"""On-demand Windows working set measurements and non-elevated trimming."""
import ctypes
from ctypes import wintypes as w
import os
import time

import psutil


# Deliberately allow only familiar desktop apps. Unknown tools, runtimes,
# shells, IDEs, WebView hosts and system processes are never smart targets.
APPS = {
    "chrome.exe": "Google Chrome", "msedge.exe": "Microsoft Edge",
    "firefox.exe": "Firefox", "brave.exe": "Brave", "opera.exe": "Opera",
    "wechat.exe": "WeChat", "weixin.exe": "Weixin", "qq.exe": "QQ",
    "telegram.exe": "Telegram", "discord.exe": "Discord", "slack.exe": "Slack",
    "dingtalk.exe": "DingTalk", "feishu.exe": "Feishu", "ms-teams.exe": "Teams",
    "spotify.exe": "Spotify", "cloudmusic.exe": "CloudMusic", "qqmusic.exe": "QQ Music",
    "steam.exe": "Steam", "epicgameslauncher.exe": "Epic Games Launcher",
}
SKIP = (psutil.Error, OSError)


def _handles():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    kernel.OpenProcess.restype = w.HANDLE
    kernel.CloseHandle.argtypes = [w.HANDLE]
    return kernel


def snapshot(pids=None):
    """Key by PID and creation time. Never fetch paths or command lines."""
    rows = {}
    kernel = _handles()
    for pid in psutil.pids() if pids is None else pids:
        if pid <= 4:
            continue
        # Access-denied fallbacks can enumerate the full system for each PID.
        # Hold an open process handle while measuring and skip protected rows.
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            continue
        try:
            proc = psutil.Process(pid)
            with proc.oneshot():
                name, born, rss = proc.name(), proc.create_time(), proc.memory_info().rss
            if born and name and proc.is_running():
                rows[pid, born] = (name, rss)
        except SKIP:
            continue
        finally:
            kernel.CloseHandle(handle)
    return rows


def ranking(before, after):
    rows = []
    for key in before.keys() & after.keys():
        name, old = before[key]
        current, new = after[key]
        if name != current:
            continue
        rows.append(dict(name=name, pid=key[0], before=old, after=new, delta=new-old))
    rows.sort(key=lambda r: (r["delta"], r["pid"]))
    # Bound both sides, keeping increases visible even on a busy system.
    return dict(compared=len(rows), decreased=[r for r in rows if r["delta"] < 0][:10],
                increased=[r for r in reversed(rows) if r["delta"] > 0][:10])


def _windows():
    user = ctypes.WinDLL("user32", use_last_error=True)
    enum_fn = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    user.EnumWindows.argtypes = [enum_fn, w.LPARAM]
    user.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
    user.IsWindowVisible.argtypes = user.IsIconic.argtypes = [w.HWND]
    user.GetForegroundWindow.restype = w.HWND
    visible = set()

    @enum_fn
    def visit(hwnd, unused):
        if user.IsWindowVisible(hwnd) and not user.IsIconic(hwnd):
            pid = w.DWORD()
            user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            visible.add(pid.value)
        return True

    if not user.EnumWindows(visit, 0):
        raise ctypes.WinError(ctypes.get_last_error())
    foreground = w.DWORD()
    user.GetWindowThreadProcessId(user.GetForegroundWindow(), ctypes.byref(foreground))
    visible.add(foreground.value)
    return visible


def _session(pid):
    number = w.DWORD()
    if not ctypes.windll.kernel32.ProcessIdToSessionId(pid, ctypes.byref(number)):
        raise OSError("Cannot identify session")
    return number.value


def _cpu(proc):
    t = proc.cpu_times()
    return t.user + t.system


def candidates():
    """Exclude the whole application if a window is open or the group is busy."""
    owner = psutil.Process().username()
    session = _session(os.getpid())
    visible = _windows()
    groups, blocked = {}, set()
    for pid in psutil.pids():
        try:
            proc = psutil.Process(pid)
            name = proc.name().casefold()
            if name not in APPS:
                continue
            if pid in visible:
                blocked.add(name)
            elif _session(pid) == session and proc.username() == owner:
                groups.setdefault(name, []).append((proc, proc.create_time(), _cpu(proc)))
        except SKIP:
            continue
    result = []
    if groups:
        time.sleep(.25)
    visible = _windows()
    for name, members in groups.items():
        if name in blocked or any(p.pid in visible for p, _, _ in members):
            continue
        try:
            if any(not p.is_running() or not born for p, born, _ in members):
                continue
            if sum(max(0, _cpu(p)-old) for p, _, old in members) > .04:
                continue
            size = sum(p.memory_info().rss for p, _, _ in members)
        except SKIP:
            continue
        result.append(dict(name=name, size=size, members=[(p.pid, b) for p,b,_ in members]))
    return sorted(result, key=lambda g: -g["size"])


def trim(pid, born, name):
    """Bind to the process before rechecking identity. Never retry as admin."""
    kernel = _handles()
    empty = ctypes.WinDLL("psapi", use_last_error=True).EmptyWorkingSet
    empty.argtypes = [w.HANDLE]
    empty.restype = w.BOOL
    # PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SET_QUOTA
    handle = kernel.OpenProcess(0x1000 | 0x0100, False, pid)
    if not handle:
        return False
    try:
        proc = psutil.Process(pid)
        if proc.create_time() != born or proc.name().casefold() != name:
            return False
        if pid != os.getpid() and (name not in APPS or _session(pid) != _session(os.getpid())
                                  or proc.username() != psutil.Process().username()):
            return False
        return bool(empty(handle))
    except SKIP:
        return False
    finally:
        kernel.CloseHandle(handle)


def trim_selected(selected):
    # Re-scan after the user confirms. Never add a newly started process.
    allowed = {g["name"]: set(g["members"]) for g in candidates()}
    done = []
    for group in selected:
        name = group["name"]
        if name not in APPS or name not in allowed:
            continue
        visible = _windows()
        if any(pid in visible for pid, _ in group["members"]):
            continue
        for pid, born in group["members"]:
            if (pid, born) in allowed[name] and trim(pid, born, name):
                done.append((pid, born))
    return done
