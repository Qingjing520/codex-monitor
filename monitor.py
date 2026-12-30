"""Local-only monitor for Codex session metadata and history."""

import argparse
import hashlib
import http.client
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
import uuid
import webbrowser

import psutil
from pathlib import Path
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from collections import defaultdict


def load_local_module(name):
    spec = importlib.util.spec_from_file_location(
        "monitor_" + name, Path(__file__).with_name(name + ".py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


FROZEN = getattr(sys, "frozen", False)
if FROZEN:
    # Static imports keep both modules inside the single-file application.
    import history
    import usage
else:
    history = load_local_module("history")
    usage = load_local_module("usage")
usage_index = usage.UsageIndex()
usage_lock = threading.Lock()

ASSETS = Path(__file__).resolve().parent
BASE = Path(sys.executable).resolve().parent if FROZEN else ASSETS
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


# Cache only the source, revision, timestamps and event names. Invalid or
# incomplete records cannot establish that the last turn actually ended.
TAIL_SIZE = 512 * 1024
TERMINAL = {"task_complete", "turn_aborted"}
PENDING = {"task_started", "user_message"}


def _event_tail(path, size):
    with path.open("rb") as fp:
        if path.suffix == ".jsonl":
            fp.seek(max(0, size - TAIL_SIZE - 1))
            return fp.read(TAIL_SIZE + 1)

        import zstandard

        # Zstd streams cannot seek backward. Check every frame's end marker
        # so truncation cannot silently surface a previous turn's completion.
        tail = bytearray()
        decoder = None
        try:
            while chunk := fp.read(2048):
                while chunk:
                    if decoder is None:
                        decoder = zstandard.ZstdDecompressor().decompressobj()
                    tail.extend(decoder.decompress(chunk))
                    del tail[: -TAIL_SIZE - 1]
                    chunk = decoder.unused_data
                    if decoder.eof:
                        decoder = None
            if decoder is not None:
                return b""
        except zstandard.ZstdError:
            return b""
        return bytes(tail)


def events(root, path, tid):
    if not path:
        return None, [], 0, usage.Origin()
    path = history.rollout_path(root, tid, path)
    stat = path.stat()
    revision = (stat.st_mtime_ns, stat.st_size, stat.st_ino, path.suffix)
    if path in cache and cache[path][0] == revision:
        return cache[path]
    header = usage.file_origin(path, tid)
    data = _event_tail(path, stat.st_size)
    if len(data) > TAIL_SIZE:
        data = data.partition(b"\n")[2]
    seen = []
    for line in reversed(data.splitlines()):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
            if record["type"] != "event_msg":
                continue
            payload = record["payload"]
            kind = payload["type"]
            if kind == "item_completed" and payload["item"]["type"] == "UserMessage":
                kind = "user_message"
            if kind in TERMINAL or kind in PENDING or kind == "error":
                ts = datetime.fromisoformat(record["timestamp"]).timestamp()
                seen.append((int(ts), kind))
                if len(seen) == 6:
                    break
        except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
            # Never reach past a damaged tail to find an older completion.
            break
    after = path.stat()
    if revision != (after.st_mtime_ns, after.st_size, after.st_ino, path.suffix):
        return None, [], int(after.st_mtime), header
    cache[path] = (revision, seen, int(stat.st_mtime), header)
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
        if kind in PENDING:
            return "recent" if now - latest <= 180 else "quiet"
        return "offline"
    if now - latest > 180:
        return "quiet"
    return "busy" if kind in ("task_started", "user_message") else "recent"


def main_thread_filter(fields):
    # Some legacy threads record their source only in the rollout header.
    return "coalesce(source,'') not like '%subagent%'" if "source" in fields else "1"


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
        base = f"select {query} from threads where {main_thread_filter(fields)} "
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
            revision, ev, stamp, header = events(root, r["rollout_path"] or "", i)
        except (ImportError, OSError, ValueError):
            revision, ev, stamp, header = None, [], 0, usage.Origin()
        source = usage.merge_origin(usage.origin(r["source"], r["originator"]), header)
        if source.agent:
            continue
        latest = max(ts, stamp, r["updated_at"] or 0)
        status = state(ev, latest, live, retry[i], now, failures.get(i, 0))
        client = usage.CHANNEL_LABELS[source.channel]
        archived = bool(r["archived"])
        # The presence of a process is only a hint. Archiving and deletion
        # require a positive end marker, even after a lost PID or an error.
        blocked = ""
        if not logs or not ev:
            blocked = "缺少日志或明确的结束记录，已暂停归档和删除。"
        elif ev[0][1] not in TERMINAL:
            blocked = "未确认本轮已结束，已暂停归档和删除。"
        elif (retry[i] and retry[i][-1][0] >= ev[0][0]) or (
            i in failures and failures[i] >= ev[0][0]
        ):
            # Both sources report whole seconds. A tie leaves ordering unclear.
            blocked = "检测到重试或失败记录，无法确认之后已结束。"
        if CLI is None:
            blocked = "未找到 Codex 可执行文件，可设置 CODEX_MONITOR_CLI。"
        # Restoring visibility does not resume a turn or remove any history.
        # Older archives can lack lifecycle events and process records.
        restore_blocked = blocked
        if archived:
            if CLI is not None and not live:
                restore_blocked = ""
            status = "archived"
        version = hashlib.sha256(
            repr((tuple(r), revision, ev[:1])).encode()
        ).hexdigest()
        result.append(
            dict(
                id=i,
                home=root.name,
                root=store_id(root),
                version=version,
                archived=archived,
                archivedAt=r["archived_at"],
                blocked=blocked,
                restoreBlocked=restore_blocked,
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
    tool = "nvidia-smi"
    if os.name == "nt":
        candidates = [
            Path(os.environ["SystemRoot"]) / "System32" / "nvidia-smi.exe",
            Path(os.environ.get("ProgramFiles", ""))
            / "NVIDIA Corporation"
            / "NVSMI"
            / "nvidia-smi.exe",
        ]
        tool = next((p for p in candidates if p.is_absolute() and p.is_file()), None)
        if tool is None:
            return
    while True:
        try:
            result = subprocess.check_output(
                [
                    tool,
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


def stores(warnings=None):
    roots = [HOME / ".codex"]
    if os.getenv("CODEX_HOME"):
        roots.append(Path(os.environ["CODEX_HOME"]))
    # Extra local homes live outside version control and cannot be set via HTTP.
    config = BASE / "homes.json"
    try:
        extra = json.loads(config.read_text(encoding="utf-8-sig"))
        if not isinstance(extra, list) or not all(
            isinstance(value, str) and Path(value).is_absolute() for value in extra
        ):
            raise ValueError
        roots.extend([Path(value).resolve() for value in extra])
    except FileNotFoundError:
        pass
    except (OSError, ValueError, RuntimeError):
        if warnings is not None:
            warnings.append("homes.json 无法读取，请检查额外的会话目录配置")
    return {store_id(root): root for root in dict.fromkeys(p.resolve() for p in roots)}


def usage_snapshot(now=None):
    # Scanning large archives must never block the status or management lock.
    with usage_lock:
        records = []
        warnings = []
        for store, root in stores(warnings).items():
            try:
                db = dbpath(root, "state")
                if db is None:
                    continue
                conn = connect(db)
                try:
                    fields = {
                        col[1] for col in conn.execute("pragma table_info(threads)")
                    }
                    columns = (
                        "id",
                        "rollout_path",
                        "source",
                        "archived",
                        "tokens_used",
                        "originator",
                    )
                    query = ",".join(
                        col if col in fields else "NULL" for col in columns
                    )
                    rows = conn.execute("select " + query + " from threads").fetchall()
                finally:
                    conn.close()
                for tid, path, source, archived, tokens, client in rows:
                    if not isinstance(tid, str) or not isinstance(
                        path, (str, type(None))
                    ):
                        warnings.append("Invalid session")
                        continue
                    origin = usage.origin(source, client)
                    records.append(
                        (root, store, tid, path, origin, bool(archived), tokens)
                    )
            except (OSError, sqlite3.Error):
                warnings.append("Unavailable store")
        result = usage_index.report(records, history.rollout_path, now)
        result["unavailable"] = bool(warnings)
        return result


def snapshot():
    now = int(time.time())
    procs = processes()
    warnings = []
    data = []
    for root in stores(warnings).values():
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
        if os.name == "nt" and path.suffix.lower() != ".exe":
            return None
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
        fields = {col[1] for col in conn.execute("pragma table_info(threads)")}
        row = conn.execute(
            f"select rollout_path from threads where id=? and {main_thread_filter(fields)}",
            (tid,),
        ).fetchone()
    finally:
        conn.close()
    if not row or not row[0]:
        raise Refused("会话已移除或未保存。")
    try:
        path = history.rollout_path(root, tid, row[0])
        if usage.file_origin(path, tid).agent:
            raise Refused("仅支持主会话记录。")
        return history.load_page(root, tid, row[0], req)
    except ValueError as exc:
        raise Refused("未能核对会话文件或记录。") from exc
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
    blocked = (
        row.get("restoreBlocked", row["blocked"])
        if action == "unarchive"
        else row["blocked"]
    )
    if blocked:
        raise Refused(blocked)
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
            cwd=HOME if FROZEN else BASE,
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


# Login tickets are single-use, short-lived, and scoped to the OS user.
# The persistent desktop shortcut contains neither a ticket nor a session token.
TICKET_DIR = Path(os.environ.get("LOCALAPPDATA") or HOME) / ".codex-monitor"
TICKET_SECONDS = 90
HEALTH = b"CodexMonitor2"
ticket_lock = threading.Lock()


def issue_ticket():
    TICKET_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    if TICKET_DIR.is_symlink() or (
        os.name != "nt" and TICKET_DIR.stat().st_mode & 0o077
    ):
        raise PermissionError("Monitor login directory must be private")
    for old in TICKET_DIR.glob("login-*.once"):
        try:
            if time.time() - old.stat().st_mtime > TICKET_SECONDS:
                old.unlink()
        except OSError:
            pass
    ticket = secrets.token_urlsafe(32)
    ident = hashlib.sha256(ticket.encode("ascii")).hexdigest()
    # Never write a usable credential to disk.
    marker = TICKET_DIR / f"login-{ident}.once"
    with marker.open("xb"):
        pass
    return ticket


def redeem_ticket(ticket, started):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{43}", ticket):
        return False
    ident = hashlib.sha256(ticket.encode("ascii")).hexdigest()
    marker = TICKET_DIR / f"login-{ident}.once"
    with ticket_lock:
        try:
            created = marker.stat().st_mtime
            if marker.is_symlink() or not marker.is_file():
                return False
            marker.unlink()
        except OSError:
            return False
    return created >= started - 1 and -1 <= time.time() - created <= TICKET_SECONDS


def launch_browser():
    # URL fragments do not go into HTTP requests. The UI clears it immediately.
    if not webbrowser.open(URL + "/#login=" + issue_ticket()):
        raise OSError("No default browser available")


# Public assets are an explicit allowlist. Local user files stay inaccessible.
PUBLIC_ASSETS = {
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "application/javascript"),
    "/codex-monitor.png": ("codex-monitor.png", "image/png"),
    "/favicon.ico": ("codex-monitor.ico", "image/x-icon"),
}
if FROZEN:
    PUBLIC_ASSETS["/LICENSES.txt"] = ("LICENSES.txt", "text/plain")
else:
    PUBLIC_ASSETS["/LICENSES.txt"] = ("LICENSE", "text/plain")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data, typ, status=200):
        self.send_response(status)
        if not typ.startswith("image/"):
            typ += "; charset=utf-8"
        self.send_header("Content-Type", typ)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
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

    def authenticated(self):
        provided = self.headers.get("X-Monitor-Token", "")
        return provided.isascii() and secrets.compare_digest(
            provided, self.server.access_token
        )

    def do_GET(self):
        global last
        if not self.valid():
            return self.send_error(403)
        if self.path in ("/api/status", "/api/usage"):
            if not self.authenticated():
                return self.send_error(401)
            if self.path == "/api/usage":
                return self.reply(
                    json.dumps(usage_snapshot()).encode(), "application/json"
                )
            with lock:
                if not last or time.time() - last["now"] >= 3:
                    last = snapshot()
                data = json.dumps(last, ensure_ascii=False).encode()
            return self.reply(data, "application/json")
        if self.path == "/health":
            return self.reply(HEALTH, "text/plain")
        if self.path in PUBLIC_ASSETS:
            filename, content_type = PUBLIC_ASSETS[self.path]
            try:
                data = (ASSETS / filename).read_bytes()
            except OSError:
                return self.send_error(404)
            return self.reply(data, content_type)
        self.send_error(404)

    def do_POST(self):
        # Consume the bounded request body before replying. Closing a socket
        # with unread data can reset the connection on Windows, hiding a 401.
        try:
            self.connection.settimeout(6)
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 <= length <= 2048 or self.headers.get("Transfer-Encoding"):
                return self.send_error(400)
            body = self.rfile.read(length)
            if len(body) != length:
                return self.send_error(400)
        except (OSError, ValueError):
            return self.send_error(400)
        if not self.valid() or self.headers.get("Origin") != URL:
            return self.send_error(403)
        if self.path == "/api/unlock":
            ticket = self.headers.get("X-Monitor-Login", "")
            if not redeem_ticket(ticket, self.server.started):
                return self.send_error(401)
            return self.reply(
                json.dumps({"token": self.server.access_token}).encode(),
                "application/json",
            )
        if not self.authenticated():
            return self.send_error(401)
        if self.path in ("/api/prepare", "/api/commit", "/api/history"):
            if (
                self.headers.get("X-Monitor")
                != ("history" if self.path == "/api/history" else "manage")
                or self.headers.get_content_type() != "application/json"
            ):
                return self.send_error(403)
            code = 200
            try:
                req = json.loads(body)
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

        if self.path != "/stop" or self.headers.get("X-Monitor") != "stop":
            return self.send_error(403)
        self.reply(b"ok", "text/plain")
        threading.Thread(target=self.server.shutdown, daemon=True).start()


class LocalMonitor(ThreadingHTTPServer):
    # WinSock's SO_REUSEADDR permits multiple listeners on one port.
    allow_reuse_address = False

    def __init__(self, *args, **kwargs):
        self.access_token = secrets.token_urlsafe(32)
        self.started = time.time()
        super().__init__(*args, **kwargs)

    def server_bind(self):
        import socket

        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def main(args):
    global PORT, URL
    parser = argparse.ArgumentParser(description="Codex Monitor")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--silent", action="store_true")
    parser.add_argument("--check", action="store_true")
    options = parser.parse_args(args)
    if not 1024 <= options.port <= 65535:
        parser.error("port must be between 1024 and 65535")
    PORT = options.port
    URL = f"http://{HOST}:{PORT}"
    if FROZEN and os.name == "nt":
        # Do not pass the bootloader's private DLL search directory to other apps.
        import ctypes

        ctypes.windll.kernel32.SetDllDirectoryW(None)
    if not all((ASSETS / name).is_file() for name, _ in PUBLIC_ASSETS.values()):
        raise FileNotFoundError("Missing monitor assets")
    if options.check:
        return
    try:
        server = LocalMonitor((HOST, PORT), Handler)
    except OSError:
        # Only reuse a local Monitor. Never follow redirects from a busy port.
        conn = http.client.HTTPConnection(HOST, PORT, timeout=2)
        try:
            conn.request("GET", "/health")
            response = conn.getresponse()
            if response.status != 200 or response.read(32) != HEALTH:
                raise OSError("Port is already in use")
        finally:
            conn.close()
        if not options.silent:
            launch_browser()
        return
    with server:
        if not options.silent:
            launch_browser()
        threading.Thread(target=gpu_loop, daemon=True).start()
        server.serve_forever()


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, http.client.HTTPException) as exc:
        if not FROZEN or os.name != "nt":
            raise
        if "--silent" not in sys.argv and "--check" not in sys.argv:
            import ctypes

            ctypes.windll.user32.MessageBoxW(
                None,
                f"无法启动 Codex Monitor（{type(exc).__name__}）。\n"
                f"请检查本机端口 {PORT}、默认浏览器和临时目录权限。",
                "Codex Monitor",
                0x10,
            )
        sys.exit(1)
