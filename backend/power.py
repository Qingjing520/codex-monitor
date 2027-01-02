"""One-shot, explicitly confirmed Windows shutdown after local Codex work ends."""

import math
import json
from datetime import datetime, timedelta
import re
import tempfile
import os
from pathlib import Path
import secrets
import subprocess
import threading
import time


def shutdown_windows():
    # The grace period belongs to Monitor. Windows implies /f for a positive /t.
    if os.name != "nt":
        raise OSError("Windows required")
    exe = Path(os.environ["SystemRoot"]) / "System32" / "shutdown.exe"
    if not exe.is_absolute():
        raise OSError("Missing Windows system directory")
    subprocess.run(
        [str(exe), "/s", "/t", "0"],
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=10,
    )


class Refused(Exception):
    pass


GRACE = 60
STOPPED = {"done", "unsuccessful"}


class Inspection(dict):
    """Decisions are separate from transient labels, counters and explanations."""

    def __init__(self):
        super().__init__()
        self.blockers = {}
        self.metrics = {}


def blockers(rows):
    details = getattr(rows, "blockers", {})
    return [
        details.get(k, dict(name="待核实的会话", reason="缺少可靠结束记录"))
        for k, (state, _) in rows.items()
        if state not in STOPPED
    ]


def settings(grace=GRACE, guard=False, wait=0, until=""):
    if (
        type(grace) is not int
        or grace not in (30, 60, 120, 300)
        or type(guard) is not bool
        or type(wait) is not int
        or wait not in (0, 15, 30, 60, 120)
        or not isinstance(until, str)
        or (until and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", until))
    ):
        raise Refused("关机选项无效，请重新选择。")
    cutoff = None
    if until:
        h, m = map(int, until.split(":"))
        now = datetime.now()
        cutoff = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if cutoff <= now:
            cutoff += timedelta(days=1)
        cutoff = int(cutoff.timestamp())
    return dict(grace=grace, guard=guard, wait=wait, cutoff=cutoff)


REPORT_FIELDS = (
    "started",
    "finished",
    "completed",
    "interrupted",
    "skipped",
    "retries",
    "tokens",
    "partial",
    "result",
)


def read_report(path):
    if path:
        try:
            doc = json.loads(path.read_text("utf-8"))
            if (
                isinstance(doc, dict)
                and set(doc) == set(REPORT_FIELDS)
                and all(type(v) is int and v >= 0 for v in doc.values())
            ):
                return doc
        except (OSError, ValueError, RecursionError):
            pass


def write_report(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as fp:
        fp.write(json.dumps(report).encode())
    try:
        os.replace(fp.name, path)
    finally:
        Path(fp.name).unlink(missing_ok=True)


class Plan:
    """Each confirmation owns a separate stop event. A stale worker cannot fire."""

    def __init__(self, inspect, execute, alert, *, scripts=None, report_path=None):
        self.inspect = inspect
        self.execute = execute
        self.alert = alert
        self.lock = threading.RLock()
        self.pending = self.run = self.deadline = None
        self.message = ""
        self.closed = False
        self.revision = 0
        self.scripts = scripts
        self.report_path = report_path
        self.report = read_report(report_path)
        self.options = settings()
        self.blocked = []
        self.since = None
        self.report_error = False

    def status(self):
        with self.lock:
            return dict(
                enabled=self.run is not None,
                message=self.message,
                seconds=(
                    None
                    if self.deadline is None
                    else max(0, math.ceil(self.deadline - time.monotonic()))
                ),
                revision=self.revision,
                blockers=self.blocked,
                options=self.options,
                started=self.since,
                report=self.report,
                reportError=self.report_error,
            )

    def prepare(self, **params):
        options = settings(**params)
        with self.lock:
            if self.run or self.closed:
                raise Refused("已启用自动关机或服务正在退出。")
            revision = self.revision
        try:
            roots, rows = self.inspect()
            extra = self.scripts() if options["guard"] else []
        except Exception as exc:
            raise Refused("无法核对全部会话，请检查会话目录、数据库和日志。") from exc
        if not rows:
            raise Refused("没有可核对的会话，无法启用。")
        with self.lock:
            if self.revision != revision or self.closed:
                raise Refused("状态已变化，请重试。")
            code = secrets.token_urlsafe(32)
            self.pending = (code, time.monotonic() + 90, roots, rows, options, extra)
            return dict(
                token=code,
                total=len(rows),
                waiting=sum(s not in STOPPED for s, _ in rows.values()),
                ended=sum(s == "unsuccessful" for s, _ in rows.values()),
                blockers=blockers(rows) + extra,
                options=options,
            )

    def confirm(self, code):
        with self.lock:
            if (
                not self.pending
                or not code.isascii()
                or not secrets.compare_digest(self.pending[0], code)
            ):
                raise Refused("确认无效或已使用，请重新点击自动关机。")
            _, expires, roots, rows, options, extra = self.pending
            self.pending = None
            if self.closed or self.run or time.monotonic() >= expires:
                raise Refused("确认已过期，请重新点击自动关机。")
            self.roots, self.previous, self.options = roots, rows, options
            self.since = time.time()
            self.baseline = dict(rows)
            self.metrics0 = dict(getattr(rows, "metrics", {}))
            self.outcomes = {}
            self.totals = {}
            self.observed = {}
            self.blocked = blockers(rows) + extra
            self.run = threading.Event()
            self.last_check = None
            self.deadline = None
            self.revision += 1
            self.message = "正在核对所有会话"
            threading.Thread(target=self._watch, args=(self.run,), daemon=True).start()
            return self.status()

    def cancel(self, message="", *, close=False):
        with self.lock:
            self.closed |= close
            self.pending = None
            if self.run:
                self.run.set()
            self.run = self.deadline = None
            self.previous = {}
            self.since = None
            self.blocked = []
            self.observed = {}
            self.metrics0 = {}
            self.totals = {}
            self.baseline = {}
            self.outcomes = {}
            self.message = message
            self.revision += 1
            return self.status()

    def _hold(self, message):
        """An incomplete check breaks continuous idle time, not authorization."""
        self.deadline = self.last_check = None
        self.blocked = []
        self.observed = {}
        self.message = message
        self.revision += 1

    def _watch(self, run):
        while not run.is_set():
            try:
                notice = self._check(run)
            except Exception:
                with self.lock:
                    if self.run is not run:
                        return
                    self._hold("暂时无法核对全部会话，保留关机计划并自动重查")
                    notice = None
            if notice:
                try:
                    self.alert(notice)
                except Exception:
                    with self.lock:
                        if self.run is run:
                            self.message = (
                                "所有会话已停止工作，托盘提醒发送失败，倒计时继续"
                            )
                            self.revision += 1
            run.wait(2)

    def _track(self, rows):
        for key, record in rows.items():
            if record != self.baseline.get(key) and record[0] in STOPPED:
                self.outcomes[key] = record[0]
        for key, (value, retries) in getattr(rows, "metrics", {}).items():
            before = self.metrics0.get(key, (0, ()))[0]
            valid = type(before) is int and type(value) is int and value >= before
            delta = value - before if valid else 0
            count = sum(t >= self.since for t in retries)
            old = self.totals.get(key, (0, 0, False))
            self.totals[key] = (
                max(delta, old[0]),
                max(count, old[1]),
                old[2] or not valid,
            )

    def _finish(self, skipped):
        self.report = dict(
            started=int(self.since),
            finished=int(time.time()),
            completed=sum(v == "done" for v in self.outcomes.values()),
            interrupted=sum(v == "unsuccessful" for v in self.outcomes.values()),
            skipped=skipped,
            retries=sum(v[1] for v in self.totals.values()),
            tokens=sum(v[0] for v in self.totals.values()),
            partial=int(any(v[2] for v in self.totals.values())),
            result=0,
        )
        self._save()

    def _save(self):
        if self.report_path:
            try:
                write_report(self.report_path, self.report)
                self.report_error = False
            except OSError:
                self.report_error = True

    def _waiting(self, rows, now):
        # A timeout is opt-in and only applies to an explicit, unchanged
        # request for input. It never applies to errors, retries or lost logs.
        current = {}
        blocked = []
        skipped = 0
        wall = time.time()
        cutoff = self.options["cutoff"]
        limit = self.options["wait"] * 60
        for key, (state, _) in rows.items():
            if state in STOPPED:
                continue
            item = getattr(rows, "blockers", {}).get(
                key, dict(name="待核实的会话", reason="缺少可靠结束记录")
            )
            if (
                item.get("canExpire")
                and item.get("status") == "waiting"
                and not item.get("tools")
                and (limit or cutoff)
            ):
                fingerprint = (key, item["pendingSince"], item["activity"])
                first, observed = self.observed.get(fingerprint, (now, wall))
                current[fingerprint] = (first, observed)
                if (limit and now - first >= limit) or (
                    cutoff and observed <= cutoff <= wall
                ):
                    skipped += 1
                    continue
            blocked.append(item)
        self.observed = current
        return blocked, skipped

    def _check(self, run):
        # Never hold the cancellation lock while waiting for a log or DB read.
        start = time.monotonic()
        roots, rows = self.inspect()
        extra = self.scripts() if self.options["guard"] else []
        now = time.monotonic()
        with self.lock:
            if self.run is not run:
                return
            self.revision += 1
            missing = self.previous.keys() - rows.keys()
            if (
                not rows
                or not self.roots.issubset(roots)
                or any(self.previous[k][0] not in STOPPED for k in missing)
            ):
                self._hold("监控记录不完整，保留关机计划并自动重查")
                return
            self.roots = roots
            # Restart after any change, including a short turn between polls,
            # sleep/resume, a delayed scan, or a newly discovered conversation.
            if (
                rows != self.previous
                or self.last_check is None
                or now - self.last_check > 10
            ):
                self.deadline = None
            if self.last_check is not None and now - self.last_check > 10:
                self.observed = {}
            self.previous, self.last_check = rows, now
            self._track(rows)
            self.blocked, skipped = self._waiting(rows, now)
            self.blocked.extend(extra)
            waiting = len(self.blocked)
            if waiting:
                self.deadline = None
                self.message = f"等待 {waiting} 项任务停止工作或确认状态"
                return
            if self.deadline is None:
                grace = self.options["grace"]
                self.deadline = now + grace
                self.message = (
                    f"按本次选项跳过 {skipped} 个超时待回复请求"
                    if skipped
                    else "所有受监控的会话均已停止工作"
                )
                return f"{grace} 秒后将关闭电脑。可在面板或托盘右键菜单取消。"
            if start < self.deadline:
                return
            # This scan began after the deadline. Consume authorization before
            # invoking Windows, even if Windows rejects the request.
            self._finish(skipped)
            self.cancel("已向 Windows 请求关机")
            try:
                self.execute()
                self.report = {**self.report, "result": 1}
                self._save()
            except Exception:
                self.report = {**self.report, "result": 2}
                self._save()
                self.message = "关机请求失败，已停止自动关机。请检查 Windows 权限。"
                return self.message
