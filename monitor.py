"""Local-only monitor for Codex session metadata and history."""

import hashlib
import importlib.util
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
import tomllib
import urllib.request
import uuid
import webbrowser

import psutil
from pathlib import Path
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from collections import defaultdict

_spec = importlib.util.spec_from_file_location(
    "monitor_history", Path(__file__).with_name("history.py")
)
history = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(history)

BASE = Path(__file__).resolve().parent
HOST = "127.0.0.1"
PORT = 18763
URL = f"http://{HOST}:{PORT}"
HOME = Path.home()
cache = {}
logcache = {}


def connect(p):
    conn = sqlite3.connect(p.as_uri() + "?mode=ro", uri=True, timeout=0.45)
    conn.row_factory = sqlite3.Row
    conn.execute("pragma query_only=ON")
    return conn


def dbpath(root, prefix):
    return max(
        root.glob(prefix + "_*.sqlite"), key=lambda p: p.stat().st_mtime, default=None
    )


def events(root, path):
    # Read event headers only. Never forward the text or tool payload.
    if not path:
        return 0, [], 0
    path = Path(path.removeprefix("\\\\?\\")).resolve()
    if not path.is_relative_to(root.resolve()) or path.suffix != ".jsonl":
        return 0, [], 0
    stat = path.stat()
    stamp = stat.st_mtime
    if path in cache and cache[path][0] == stamp:
        return cache[path]
    seen = []
    with path.open("rb") as f:
        end = stat.st_size
        tail = b""
        while end > 0 and stat.st_size - end < 24 * 1024 * 1024:
            start = max(0, end - 196608)
            f.seek(start)
            part = f.read(end - start) + tail
            end = start
            lines = part.split(b"\n")
            if start:
                tail = lines.pop(0)[:200]
            for line in reversed(lines):
                m = re.match(
                    rb'^\{"timestamp":"([^"]+)".{0,60}?"type":"event_msg","payload":\{"type":"(task_started|task_complete|turn_aborted|error|user_message)"',
                    line[:190],
                )
                if m:
                    t = datetime.fromisoformat(m[1].decode()).timestamp()
                    seen.append((int(t), m[2].decode()))
                    if len(seen) >= 6 or (
                        len(seen) == 1 and seen[0][1] == "task_started"
                    ):
                        break
            if seen:
                break
    cache[path] = (stamp, seen, int(stamp))
    return cache[path]


def state(ev, latest, live, retries, now, failed):
    t, kind = ev[0] if ev else (0, "")
    if failed and failed >= max(t, latest - 2):
        return "failed"
    if (
        retries
        and retries[-1][0] > t
        and retries[-1][0] >= latest - 2
        and now - retries[-1][0] < 100
        and live
    ):
        return "retry"
    if kind in ("turn_aborted", "task_complete", "error"):
        return {"turn_aborted": "stop", "task_complete": "done", "error": "failed"}[
            kind
        ]
    if not live:
        return "offline"
    if now - latest > 180:
        return "quiet"
    return "busy" if kind in ("task_started", "user_message") else "recent"


def collect(root, procs, now, warnings, target=None):
    db = dbpath(root, "state")
    if not db:
        return []
    conn = connect(db)
    try:
        fields = {x[1] for x in conn.execute("pragma table_info(threads)")}
        cols = [
            "id",
            "name",
            "source",
            "originator",
            "cwd",
            "model_provider",
            "model",
            "reasoning_effort",
            "updated_at",
            "updated_at_ms",
            "archived",
            "archived_at",
            "rollout_path",
        ]
        query = ",".join(x if x in fields else "NULL AS " + x for x in cols)
        base = "select " + query + " from threads where source not like '%subagent%' "
        if target:
            rows = conn.execute(base + "and id=?", (target,)).fetchall()
        else:
            rows = conn.execute(base + "order by updated_at desc").fetchall()
    finally:
        conn.close()
    if not rows:
        return []
    retry = defaultdict(list)
    touch = {}
    failures = {}
    logs = dbpath(root, "logs")
    if logs:
        conn = connect(logs)
        try:
            for row in rows:
                tid = row["id"]
                hit = conn.execute(
                    "select ts,process_uuid from logs where thread_id=? order by ts desc,ts_nanos desc limit 1",
                    (tid,),
                ).fetchone()
                if hit:
                    touch[tid] = tuple(hit)
            limit = conn.execute("select coalesce(max(id),0) from logs").fetchone()[0]
            offset, seen = logcache.get(logs, (0, []))
            if limit < offset:
                offset, seen = 0, []
            recent = conn.execute(
                """select thread_id,ts,target,substr(feedback_log_body,-450) from logs
                where id>? and id<=? and ts>=? and thread_id is not null and (target='codex_core::responses_retry' or
                (target='codex_core::session::turn' and level in ('WARN','ERROR'))) order by id""",
                (offset, limit, now - 86400),
            )
            seen = [e for e in seen if e[1] >= now - 86400]
            for tid, ts, target, msg in recent:
                if target.endswith("responses_retry"):
                    code = re.search(r"http_status_code=(\d{3})", msg)
                    seen.append((tid, ts, code[1] if code else "其他"))
                elif (
                    "unexpected status" in msg.lower()
                    or "stream disconnected" in msg.lower()
                ):
                    seen.append((tid, ts, "fail"))
            logcache[logs] = (limit, seen)
            for tid, ts, code in seen:
                if code == "fail":
                    failures[tid] = ts
                else:
                    retry[tid].append((ts, code))
        finally:
            conn.close()
    else:
        warnings.append(root.name + " 无日志库")
    result = []
    for r in rows:
        i = r["id"]
        ts, proc = touch.get(i, (0, ""))
        m = re.match("pid:(\\d+):", proc or "")
        pid = int(m[1]) if m else 0
        live = pid in procs and ts >= procs[pid] - 2
        try:
            _, ev, stamp = events(root, r["rollout_path"] or "")
        except (OSError, ValueError):
            ev, stamp = [], 0
        latest = max(ts, stamp, r["updated_at"] or 0)
        status = state(ev, latest, live, retry[i], now, failures.get(i, 0))
        src = r["source"]
        client = (
            "CLI"
            if src == "cli"
            else (
                "App"
                if "desktop" in (r["originator"] or "").lower()
                else "IDE / App" if src == "vscode" else "其他"
            )
        )
        archived = bool(r["archived"])
        # Never infer that an active turn is safe to change simply because it is quiet.
        blocked = (
            "会话仍有活动，请等本轮结束后再操作。"
            if status in ("busy", "retry", "recent", "quiet")
            else ""
        )
        if live and ev and ev[0][1] in ("task_started", "user_message"):
            blocked = "会话可能仍在执行，请等本轮结束后再操作。"
        if CLI is None:
            blocked = "未找到 Codex 可执行文件，可设置 CODEX_MONITOR_CLI。"
        if not logs:
            blocked = "无法核对运行状态，暂时禁止操作。"
        if archived:
            status = "archived"
        version = hashlib.sha256(repr((tuple(r), stamp, ev[:1])).encode()).hexdigest()
        result.append(
            dict(
                id=i,
                home=root.name,
                root=store_id(root),
                version=version,
                archived=archived,
                archivedAt=r["archived_at"],
                blocked=blocked,
                name=(r["name"] or "会话 " + i[:8])[:100],
                client=client,
                cwd=(r["cwd"] or "").removeprefix("\\\\?\\"),
                model=r["model"] or "—",
                provider=r["model_provider"] or "—",
                effort=r["reasoning_effort"] or "—",
                pid=pid if live else None,
                last=latest,
                status=status,
                events=ev,
                retry=retry[i],
                failed=failures.get(i),
            )
        )
    return result


gpu = None


def gpu_loop():
    global gpu
    while True:
        try:
            result = subprocess.check_output(
                [
                    "nvidia-smi",
                    "--query-gpu=utilization.gpu,memory.used,memory.total",
                    "--format=csv,noheader,nounits",
                ],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=4,
            )
            gpu = list(map(int, result.splitlines()[0].split(b",")))
        except Exception:
            gpu = None
        time.sleep(10)


def claims(warnings):
    records = []
    if not (BASE / "projects.json").is_file():
        return records
    try:
        for root in json.loads(
            (BASE / "projects.json").read_text(encoding="utf-8-sig")
        ):
            project = Path(root)
            for f in (project / "Collaboration" / "active").glob("task-*.json"):
                if f.stat().st_size > 65536 or f.is_symlink():
                    continue
                item = json.loads(f.read_text(encoding="utf-8-sig"))
                records.append(
                    dict(
                        project=project.name,
                        owner=str(item["owner"])[:40],
                        task=str(item["task"])[:75],
                        start=str(item["start"])[:19].replace("T", " "),
                        count=len(item["paths"]),
                    )
                )
    except (KeyError, OSError, ValueError, TypeError):
        warnings.append("部分协作记录无法读取")
    return sorted(records, key=lambda x: x["start"], reverse=True)


def processes():
    procs = {}
    for p in psutil.process_iter(["name", "create_time"]):
        if (p.info["name"] or "").lower() in ("codex.exe", "codex") and p.info[
            "create_time"
        ]:
            procs[p.pid] = p.info["create_time"]
    return procs


def store_id(root):
    return hashlib.sha256(os.fsencode(root)).hexdigest()[:24]


def stores():
    roots = [HOME / ".codex"]
    if os.getenv("CODEX_HOME"):
        roots.append(Path(os.environ["CODEX_HOME"]))
    return {store_id(root): root for root in dict.fromkeys(p.resolve() for p in roots)}


def snapshot():
    now = int(time.time())
    procs = processes()
    warnings = []
    data = []
    for root in stores().values():
        try:
            data.extend(collect(root, procs, now, warnings))
        except Exception as e:
            warnings.append(root.name + " 读取异常 " + type(e).__name__)
    return dict(
        now=now,
        claims=claims(warnings),
        rows=data,
        cpu=psutil.cpu_percent(),
        ram=psutil.virtual_memory().percent,
        gpu=gpu,
        processes=len(procs),
        warnings=warnings,
    )


lock = threading.Lock()
last = None


def find_cli():
    """Use a local executable, never a browser-provided path or shell command."""
    override = os.environ.get("CODEX_MONITOR_CLI")
    if override:
        path = Path(override).expanduser()
        return path if path.is_absolute() and path.is_file() else None
    binary = "codex.exe" if os.name == "nt" else "codex"
    for entry in os.get_exec_path():
        folder = Path(entry)
        if not folder.is_absolute():
            continue
        path = folder / binary
        if path.is_file() and os.access(path, os.X_OK):
            return path
        if os.name == "nt" and (folder / "codex.cmd").is_file():
            vendor = folder / "node_modules" / "@openai" / "codex"
            candidates = list(
                vendor.glob("node_modules/@openai/codex-win32-*/vendor/*/bin/codex.exe")
            )
            candidates.extend(vendor.glob("vendor/*-pc-windows-msvc/bin/codex.exe"))
            if len(candidates) == 1 and candidates[0].is_file():
                return candidates[0]
    return None


CLI = find_cli()
pending = {}


class Refused(Exception):
    pass


def history_page(req):
    root = stores().get(req.get("root"))
    tid = req.get("id", "")
    if not root or str(uuid.UUID(tid)) != tid:
        raise Refused("无效的会话。")
    db = dbpath(root, "state")
    if not db:
        raise Refused("会话库不存在。")
    conn = connect(db)
    try:
        row = conn.execute(
            "select rollout_path from threads where id=? and source not like '%subagent%'",
            (tid,),
        ).fetchone()
    finally:
        conn.close()
    if not row or not row[0]:
        raise Refused("会话已移除或未保存。")
    try:
        return history.load_page(root, tid, row[0], req)
    except history.HistoryError as e:
        raise Refused(str(e)) from e
    except FileNotFoundError:
        raise Refused("找不到本地对话记录，请刷新后重试。")


def validate_target(action, root, tid, version):
    if CLI is None or not CLI.is_file():
        raise Refused("本机 Codex CLI 路径已变更，请检查安装目录。")
    if (
        action not in ("archive", "unarchive", "delete")
        or not root
        or str(uuid.UUID(tid)) != tid
    ):
        raise Refused("无效操作或会话 ID。")
    # The application controls the home, never a path supplied by the browser.
    config = root / "config.toml"
    if config.exists() and tomllib.loads(config.read_text("utf-8-sig")).get(
        "sqlite_home"
    ):
        raise Refused("自定义数据库路径需要手动核对，未执行操作。")
    warnings = []
    rows = collect(root, processes(), int(time.time()), warnings, tid)
    if len(rows) != 1 or rows[0]["version"] != version:
        raise Refused("会话已变更或已移除，请刷新后重新选择。")
    row = rows[0]
    if row["blocked"]:
        raise Refused(row["blocked"])
    if action != "delete" and (action == "archive") == row["archived"]:
        raise Refused("会话归档状态已改变。")
    return row


def perform(req, prepare):
    global last
    now = time.monotonic()
    for k in list(pending):
        if pending[k][0] <= now:
            del pending[k]
    if prepare:
        if len(pending) >= 64:
            raise Refused("待确认操作过多，请稍后再试。")
        action = req.get("action")
        rid, tid, version = req.get("root"), req.get("id"), req.get("version")
        root = stores().get(rid)
        row = validate_target(action, root, tid, version)
        token = secrets.token_urlsafe(32)
        pending[token] = (now + 90, action, rid, tid, version)
        return dict(
            token=token,
            action=action,
            id=tid,
            name=row["name"],
            cwd=row["cwd"],
            home=row["home"],
        )
    ticket = pending.pop(req.get("token"), None)
    if not ticket:
        raise Refused("确认已过期或已使用，请重新选择。")
    _, action, rid, tid, version = ticket
    if req.get("id") != tid or req.get("action") != action:
        raise Refused("确认内容不匹配，未执行。")
    root = stores().get(rid)
    last = None
    validate_target(action, root, tid, version)
    args = [str(CLI), action]
    if action == "delete":
        args.append("--force")
    args.append(tid)
    env = {k: v for k, v in os.environ.items() if not k.startswith("CODEX_")}
    env["CODEX_HOME"] = str(root)
    try:
        result = subprocess.run(
            args,
            cwd=BASE,
            env=env,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        raise Refused("命令超时，结果未确认，请刷新核对。不会自动重试。")
    db = dbpath(root, "state")
    if not db:
        raise Refused("无法核对结果，请刷新确认。")
    conn = connect(db)
    try:
        found = conn.execute(
            "select archived from threads where id=?", (tid,)
        ).fetchone()
    finally:
        conn.close()
    ok = (
        found is None
        if action == "delete"
        else found and bool(found[0]) == (action == "archive")
    )
    if not ok or result.returncode:
        raise Refused("Codex 未确认完成，请核对列表并检查会话是否仍被占用。")
    return dict(ok=True)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data, typ, status=200):
        self.send_response(status)
        self.send_header("Content-Type", typ + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; frame-ancestors 'none'; base-uri 'none'",
        )
        self.end_headers()
        self.wfile.write(data)

    def valid(self):
        return self.headers.get("Host") == f"{HOST}:{PORT}" and self.headers.get(
            "Sec-Fetch-Site", "none"
        ) in ("none", "same-origin")

    def do_GET(self):
        global last
        if not self.valid():
            return self.send_error(403)
        if self.path == "/api/status":
            with lock:
                if not last or time.time() - last["now"] >= 3:
                    last = snapshot()
                data = json.dumps(last, ensure_ascii=False).encode()
            return self.reply(data, "application/json")
        if self.path == "/health":
            return self.reply(b"CodexMonitor1", "text/plain")
        if self.path in ("/", "/app.js"):
            return self.reply(
                (BASE / ("index.html" if self.path == "/" else "app.js")).read_bytes(),
                "text/html" if self.path == "/" else "application/javascript",
            )
        self.send_error(404)

    def do_POST(self):
        if self.path in ("/api/prepare", "/api/commit", "/api/history"):
            if (
                not self.valid()
                or self.headers.get("Origin") != URL
                or self.headers.get("X-Monitor")
                != ("history" if self.path == "/api/history" else "manage")
                or self.headers.get_content_type() != "application/json"
            ):
                return self.send_error(403)
            code = 200
            try:
                self.connection.settimeout(6)
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 2048:
                    return self.send_error(400)
                req = json.loads(self.rfile.read(length))
                if not isinstance(req, dict) or not all(
                    isinstance(v, str) for v in req.values()
                ):
                    return self.send_error(400)
                if self.path == "/api/history":
                    result = history_page(req)
                else:
                    with lock:
                        result = perform(req, self.path == "/api/prepare")
            except Refused as e:
                code, result = 409, dict(error=str(e))
            except (TypeError, ValueError, AttributeError):
                code, result = 400, dict(error="参数格式错误，未执行操作。")
            except (OSError, sqlite3.Error):
                code, result = 503, dict(
                    error="本地服务或会话库暂时不可用，请刷新核对。"
                )
            return self.reply(json.dumps(result).encode(), "application/json", code)

        if (
            self.path != "/stop"
            or not self.valid()
            or self.headers.get("Origin") != URL
            or self.headers.get("X-Monitor") != "stop"
        ):
            return self.send_error(403)
        self.reply(b"ok", "text/plain")
        threading.Thread(target=self.server.shutdown, daemon=True).start()


class LocalMonitor(ThreadingHTTPServer):
    # WinSock's SO_REUSEADDR permits multiple listeners on one port.
    allow_reuse_address = False

    def server_bind(self):
        import socket

        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


if __name__ == "__main__":
    try:
        server = LocalMonitor((HOST, PORT), Handler)
    except OSError:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            URL + "/health", timeout=2
        ) as r:
            if r.read(32) != b"CodexMonitor1":
                raise
        if "--silent" not in sys.argv:
            webbrowser.open(URL)
        sys.exit()
    threading.Thread(target=gpu_loop, daemon=True).start()
    if "--silent" not in sys.argv:
        webbrowser.open(URL)
    server.serve_forever()
