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
    # Static imports keep local modules inside the single-file application.
    import history
    import insights
    import power
    import tray
    import usage
else:
    history = load_local_module("history")
    insights = load_local_module("insights")
    power = load_local_module("power")
    tray = load_local_module("tray")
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
activity_cache = {}
network_cache = {}
network_index = usage.UsageIndex()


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


def events(root, path, tid, *, strict=False):
    if not path:
        return None, [], 0, usage.Origin()
    path = history.rollout_path(root, tid, path)
    stat = path.stat()
    revision = (stat.st_mtime_ns, stat.st_size, stat.st_ino, path.suffix)
    key = (path, tid, strict)
    if key in cache and cache[key][0] == revision:
        return cache[key]
    header = usage.file_origin(path, tid, strict=strict)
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
            kind = insights.event_kind(payload)
            if kind == "task_complete" and payload.get("error"):
                kind = "task_failed"
            if kind == "item_completed" and payload["item"]["type"] == "UserMessage":
                kind = "user_message"
            if (
                kind in TERMINAL
                or kind in PENDING
                or kind in ("error", "task_failed", "retrying")
            ):
                ts = datetime.fromisoformat(record["timestamp"]).timestamp()
                seen.append((ts if strict else int(ts), kind))
                if len(seen) == 6:
                    break
        except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
            # Never reach past a damaged tail to find an older completion.
            break
    if activity_cache.get((root, tid), (None,))[0] != revision:
        info = insights.activity(data)
        if info["start"] is None and info["signal"] in (
            "tool",
            "waiting",
            "busy",
            "retry",
        ):
            info["start"] = insights.earlier_start(
                path, stat.st_size - len(data), info["last"]
            )
    else:
        info = activity_cache[root, tid][1]
    after = path.stat()
    if revision != (after.st_mtime_ns, after.st_size, after.st_ino, path.suffix):
        return None, [], int(after.st_mtime), header
    activity_cache[(root, tid)] = (revision, info)
    cache[key] = (revision, seen, int(stat.st_mtime), header)
    return cache[key]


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
    if kind == "task_failed":
        return "failed"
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


def resume_profiles():
    """Map provider IDs to explicitly configured local CLI profiles only."""
    path = BASE / "resume-profiles.json"
    try:
        if path.stat().st_size > 65536:
            return {}
        mapping = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(mapping, dict):
        return {}
    return {
        name.casefold(): profile
        for name, profile in mapping.items()
        if name
        and isinstance(profile, str)
        and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}", profile)
    }


def collect(
    root,
    procs,
    now,
    warnings,
    target=None,
    *,
    power_files=None,
    rollouts=None,
    inspection=None,
):
    checking = power_files is not None
    profiles = {} if checking or target else resume_profiles()
    db = dbpath(root, "state")
    if not db:
        if checking:
            raise ValueError("No state database")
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
            "tokens_used",
        ]
        query = ",".join(x if x in fields else "NULL AS " + x for x in cols)
        condition = "1" if checking else main_thread_filter(fields)
        base = f"select {query} from threads where {condition} "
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
                """select thread_id,ts,ts_nanos,target,substr(feedback_log_body,-450) from logs
                where id>? and id<=? and ts>=? and thread_id is not null and (target='codex_core::responses_retry' or
                (target='codex_core::session::turn' and level in ('WARN','ERROR'))) order by id""",
                (offset, limit, now - 86400),
            )
            seen = [e for e in seen if e[1] >= now - 86400]
            for tid, ts, nanos, target, msg in recent:
                msg = msg or ""
                if target.endswith("responses_retry"):
                    code = insights.CODE.search(msg)
                    seen.append((tid, ts, nanos, code[1] if code else "其他"))
                elif (
                    "unexpected status" in msg.lower()
                    or "stream disconnected" in msg.lower()
                    or insights.TIMEOUT.search(msg)
                ):
                    seen.append((tid, ts, nanos, "fail"))
            logcache[logs] = (limit, seen)
            for tid, ts, nanos, code in sorted(seen, key=lambda e: (e[1], e[2] or 0)):
                ts += (nanos or 0) / 1_000_000_000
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
        if procs is None:
            # Single-target validation must recheck the PID, but need not
            # enumerate the entire machine twice per entry in a batch.
            live = False
            if pid:
                try:
                    process = psutil.Process(pid)
                    live = (
                        process.name().lower() in ("codex.exe", "codex")
                        and ts >= process.create_time() - 2
                    )
                except psutil.NoSuchProcess:
                    pass
                except (psutil.Error, OSError, OverflowError, ValueError) as exc:
                    raise Refused("无法核对关联进程，请稍后再试。") from exc
        else:
            live = pid in procs and ts >= procs[pid] - 2
        try:
            revision, ev, stamp, header = events(
                root, r["rollout_path"] or "", i, strict=checking
            )
        except (ImportError, OSError, ValueError):
            if checking:
                raise
            revision, ev, stamp, header = None, [], 0, usage.Origin()
        source = usage.merge_origin(usage.origin(r["source"], r["originator"]), header)
        if source.agent and not checking:
            continue
        if rollouts is not None and revision:
            rollouts[store_id(root), i] = (root, r["rollout_path"])
        latest = max(ts, stamp, r["updated_at"] or 0)
        status = state(ev, latest, live, retry[i], now, failures.get(i, 0))
        client = usage.CHANNEL_LABELS[source.channel]
        archived = bool(r["archived"])
        # The presence of a process is only a hint. Archiving and deletion
        # require a positive end marker, even after a lost PID or an error.
        blocked = ""
        cached, info = activity_cache.get((root, i), (None, {}))
        if not revision or cached != revision:
            info = {}
        status, details = insights.describe(
            info, status, live, retry[i], failures.get(i), now
        )
        if checking:
            path = history.rollout_path(root, i, r["rollout_path"])
            power_files[path] = (i, revision)
            end, kind = ev[0] if ev else (0, "")
            stable = (
                revision
                and end
                and end < now + 1
                and logs
                and info.get("signal") in ("done", "failed", "stop")
                and info.get("end") == end
                and all(at < end for at, _ in retry[i])
                # A final error log can be flushed after its own end event.
                # Only a later retry or new turn means the task is working again.
                and (
                    kind in ("turn_aborted", "task_failed") or failures.get(i, 0) < end
                )
            )
            outcome = "waiting"
            if stable and kind == "task_complete":
                outcome = "done"
            elif stable and kind in ("turn_aborted", "task_failed"):
                outcome = "unsuccessful"
            if inspection is not None:
                key = store_id(root), i
                inspection.metrics[key] = (
                    r["tokens_used"],
                    tuple(at for at, _ in retry[i]),
                )
                if outcome == "waiting":
                    reason = details["evidence"]
                    if not revision:
                        reason = "记录正在变化或无法核对"
                    elif kind == "error" or status == "failed":
                        reason = "出现错误，尚未确认重试是否结束"
                    elif status in ("done", "stop", "archived"):
                        reason = "结束时间和日志顺序尚未核实"
                    inspection.blockers[key] = dict(
                        name=history.sanitize((r["name"] or "会话 " + i[:8])[:100]),
                        canExpire=bool(
                            revision
                            and live
                            and status == "waiting"
                            and info.get("requests") == 1
                            and not info.get("tools")
                            and info.get("pendingSince") == info.get("last")
                            and info.get("last", 0)
                            >= max(
                                ts,
                                failures.get(i, 0),
                                retry[i][-1][0] if retry[i] else 0,
                            )
                            and kind in PENDING
                        ),
                        client="子代理" if source.agent else client,
                        archived=archived,
                        status=status,
                        reason=reason,
                        started=details["started"],
                        activity=details["activity"],
                        pendingSince=details["pendingSince"],
                        tools=details["tools"],
                        requests=details["requests"],
                    )
            # Renames, pinning and other metadata changes are not new work.
            result.append((i, (outcome, (end, kind))))
            continue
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
        if (
            status in ("tool", "waiting", "busy", "retry", "quiet", "recent")
            and not blocked
        ):
            blocked = "检测到后续活动，已暂停归档和删除。"
        # Restoring visibility does not resume a turn or remove any history.
        # Older archives can lack lifecycle events and process records.
        restore_blocked = blocked
        if archived:
            if CLI is not None and not live:
                restore_blocked = ""
            status = "archived"
            details["evidence"] = insights.EXPLAIN[status]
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
                resumeProfile=profiles.get(
                    str(r["model_provider"] or "").casefold(), ""
                ),
                effort=r["reasoning_effort"] or "—",
                pid=pid if live else None,
                last=latest,
                status=status,
                **details,
                events=ev,
                retry=[(int(t), code) for t, code in retry[i]],
                failed=int(failures[i]) if i in failures else None,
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


def script_processes():
    """Optional guard. Never inspect arguments, source paths or environment."""
    names = {
        "python.exe",
        "pythonw.exe",
        "python3.exe",
        "rscript.exe",
        "julia.exe",
        "matlab.exe",
    }
    own = {os.getpid()}
    me = psutil.Process()
    parent = me.parent()
    if (
        parent
        and parent.name().lower() == me.name().lower()
        and parent.create_time() >= me.create_time() - 5
    ):
        own.add(parent.pid)
    found = []
    for p in psutil.process_iter(["name", "create_time"]):
        name = (p.info["name"] or "").lower()
        if name in names and p.pid not in own:
            found.append(
                dict(
                    name=f"{name} · PID {p.pid}",
                    status="script",
                    started=p.info["create_time"],
                    reason="已开启独立脚本保护，等待此进程退出",
                )
            )
    return found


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
    signals = defaultdict(list)
    rollouts = {}
    for root in stores(warnings).values():
        try:
            data.extend(collect(root, procs, now, warnings, rollouts=rollouts))
        except Exception as e:
            warnings.append(root.name + " 读取异常 " + type(e).__name__)
            continue
        try:
            logs = dbpath(root, "logs")
            if logs:
                conn = connect(logs)
                try:
                    network_cache[logs] = insights.observations(
                        conn, network_cache.get(logs, (0, [])), now, days=30
                    )
                finally:
                    conn.close()
                rid = store_id(root)
                for at, tid, code, retry in network_cache[logs][1]:
                    signals[rid, tid].append((at, code, retry))
        except (OSError, sqlite3.Error, ValueError):
            warnings.append(root.name + " 网络日志暂不可用")
    indexed = {}

    def read_completions(key):
        try:
            root, stored = rollouts[key]
            path = history.rollout_path(root, key[1], stored)
            indexed[key] = network_index.read(path, key[1]).completions
        except (KeyError, OSError, ValueError, RuntimeError, usage.zstandard.ZstdError):
            if "部分网络恢复记录暂不可用" not in warnings:
                warnings.append("部分网络恢复记录暂不可用")
        return indexed.get(key, ())

    try:
        signals, completed = insights.journal(
            TICKET_DIR / f"health-{PORT}.sqlite", data, signals, now, read_completions
        )
    except (OSError, sqlite3.Error):
        warnings.append("网络历史无法保存，本次仅显示现有日志")
        completed = {key: read_completions(key) for key in signals if key in rollouts}
    return dict(
        now=now,
        network=insights.network(data, signals, now, completed, days=30),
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


def current_status():
    global last
    with lock:
        if not last or not 0 <= time.time() - last["now"] < 3:
            last = snapshot()
        return last


def inspect_work():
    """Fresh, unfiltered view of every configured store, including subagents.

    An unindexed rollout can represent a new task. Never infer idleness from
    an empty UI, a missing PID, or the absence of a recent log message.
    """

    def unreadable(error):
        raise error

    with lock:
        warnings = []
        roots = stores(warnings)
        rows = power.Inspection()
        revisions = []
        procs = processes()
        now = int(time.time())
        for key, root in roots.items():
            paths = {}
            records = collect(
                root, procs, now, warnings, power_files=paths, inspection=rows
            )
            for tid, record in records:
                rows[key, tid] = record
            found = set()
            for folder in ("sessions", "archived_sessions"):
                base = root / folder
                if not base.exists():
                    continue
                for directory, _, files in os.walk(base, onerror=unreadable):
                    for filename in files:
                        if filename.startswith("rollout-") and filename.endswith(
                            (".jsonl", ".jsonl.zst")
                        ):
                            found.add((Path(directory) / filename).resolve())
            if found != paths.keys() or len(paths) != len(records):
                raise ValueError("Incomplete rollout index")
            revisions.extend(
                (key, tid, path, revision) for path, (tid, revision) in paths.items()
            )
        if warnings or not rows:
            raise ValueError("Missing session data")
        # An earlier store may have changed while another one was being read.
        for key, tid, path, revision in revisions:
            stat = path.stat()
            if revision != (stat.st_mtime_ns, stat.st_size, stat.st_ino, path.suffix):
                rows[key, tid] = ("waiting", None)
                rows.blockers[key, tid] = dict(
                    name="会话 " + tid[:8],
                    status="unknown",
                    reason="检查期间记录已变化",
                )
        return frozenset(roots), rows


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


def history_page(req, *, export=False):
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
        if export:
            return history.markdown(root, tid, row[0])
        return history.load_page(root, tid, row[0], req)
    except ValueError as exc:
        raise Refused("未能核对会话文件或记录。") from exc
    except history.HistoryError as e:
        raise Refused(str(e)) from e
    except FileNotFoundError:
        raise Refused("找不到本地对话记录，请刷新后重试。")


search_lock = threading.Lock()


def search_history(req):
    query = req.get("query", "").strip().casefold()
    if not 1 <= len(query) <= 256:
        raise Refused("请缩短或填写检索词。")
    if not search_lock.acquire(blocking=False):
        raise Refused("正在进行另一次全文检索，请稍后再试。")
    try:
        matches = []
        skipped = 0
        warnings = []
        for rid, root in stores(warnings).items():
            try:
                db = dbpath(root, "state")
                if not db:
                    continue
                conn = connect(db)
                try:
                    fields = {
                        col[1] for col in conn.execute("pragma table_info(threads)")
                    }
                    rows = conn.execute(
                        f"select id, rollout_path from threads where {main_thread_filter(fields)}"
                    ).fetchall()
                finally:
                    conn.close()
            except (OSError, sqlite3.Error):
                skipped += 1
                continue
            for tid, stored in rows:
                try:
                    if not stored or str(uuid.UUID(tid)) != tid:
                        skipped += 1
                        continue
                    path = history.rollout_path(root, tid, stored)
                    if usage.file_origin(path, tid).agent:
                        continue
                    hit, partial = history.find(root, tid, stored, query)
                    skipped += int(bool(partial))
                    if hit:
                        matches.append(dict(id=tid, root=rid, **hit))
                except (
                    history.HistoryError,
                    ImportError,
                    OSError,
                    TypeError,
                    ValueError,
                    AttributeError,
                    RecursionError,
                ):
                    skipped += 1
        return dict(matches=matches, skipped=skipped + len(warnings))
    finally:
        search_lock.release()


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
    rows = collect(root, None, int(time.time()), warnings, tid)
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
# An installed update can stage its UI separately while an older process
# continues serving its original assets until a normal restart.
UI = "ui/" if not FROZEN and (ASSETS / "ui" / "index.html").is_file() else ""
PUBLIC_ASSETS = {
    "/": (UI + "index.html", "text/html"),
    "/app.js": (UI + "app.js", "application/javascript"),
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
        if not self.valid():
            return self.send_error(403)
        if self.path in ("/api/status", "/api/usage", "/api/power"):
            if not self.authenticated():
                return self.send_error(401)
            if self.path == "/api/power":
                return self.reply(
                    json.dumps(self.server.power.status()).encode(), "application/json"
                )
            if self.path == "/api/usage":
                return self.reply(
                    json.dumps(usage_snapshot()).encode(), "application/json"
                )
            desktop = self.server.desktop
            self.server.panel_seen.set()
            result = dict(
                current_status(), tray=desktop.settings() if desktop else None
            )
            data = json.dumps(result, ensure_ascii=False).encode()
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
        if self.path in (
            "/api/power/prepare",
            "/api/power/confirm",
            "/api/power/cancel",
        ):
            if (
                self.headers.get("X-Monitor") != "power"
                or self.headers.get_content_type() != "application/json"
            ):
                return self.send_error(403)
            plan = self.server.power
            try:
                req = json.loads(body)
                if self.path == "/api/power/cancel" and req == {}:
                    result = plan.cancel()
                elif not self.server.desktop or not self.server.desktop.visible:
                    raise power.Refused("Windows 托盘不可用，无法启用自动关机。")
                elif (
                    self.path == "/api/power/prepare"
                    and isinstance(req, dict)
                    and set(req) <= {"grace", "guard", "wait", "until"}
                ):
                    result = plan.prepare(**req)
                elif (
                    self.path == "/api/power/confirm"
                    and isinstance(req, dict)
                    and set(req) == {"token"}
                    and isinstance(req["token"], str)
                ):
                    result = plan.confirm(req["token"])
                else:
                    return self.send_error(400)
            except power.Refused as exc:
                return self.reply(
                    json.dumps({"error": str(exc)}).encode(), "application/json", 409
                )
            except (ValueError, RecursionError):
                return self.send_error(400)
            return self.reply(json.dumps(result).encode(), "application/json")
        if self.path == "/api/notifications":
            if self.headers.get("X-Monitor") != "notifications":
                return self.send_error(403)
            if body not in (b"on", b"off"):
                return self.send_error(400)
            desktop = self.server.desktop
            if not desktop or not desktop.visible:
                return self.send_error(503)
            try:
                state = desktop.set_enabled(body == b"on")
            except OSError:
                return self.send_error(503)
            return self.reply(json.dumps(state).encode(), "application/json")
        reads = ("/api/history", "/api/export", "/api/search")
        if self.path in ("/api/prepare", "/api/commit", *reads):
            if (
                self.headers.get("X-Monitor")
                != ("history" if self.path in reads else "manage")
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
                if self.path == "/api/search":
                    result = search_history(req)
                elif self.path in reads:
                    result = history_page(req, export=self.path == "/api/export")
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
        self.server.power.cancel(close=True)
        self.reply(b"ok", "text/plain")
        threading.Thread(target=self.server.shutdown, daemon=True).start()


class LocalMonitor(ThreadingHTTPServer):
    # WinSock's SO_REUSEADDR permits multiple listeners on one port.
    allow_reuse_address = False

    def __init__(self, *args, **kwargs):
        self.desktop = None
        self.power = power.Plan(
            self.check_work,
            power.shutdown_windows,
            self.power_alert,
            scripts=script_processes,
        )
        self.panel_seen = threading.Event()
        self.opening_until = 0
        self.access_token = secrets.token_urlsafe(32)
        self.started = time.time()
        super().__init__(*args, **kwargs)
        self.power.report_path = TICKET_DIR / f"last-plan-{self.server_port}.json"
        self.power.report = power.read_report(self.power.report_path)

    def check_work(self):
        result = inspect_work()
        if not self.desktop or not self.desktop.visible or self.desktop.stop.is_set():
            raise ValueError("Tray unavailable")
        return result

    def power_alert(self, text):
        if not self.desktop or not self.desktop.balloon(
            "Codex Monitor · 自动关机", text
        ):
            raise OSError("Tray unavailable")

    def shutdown(self):
        self.power.cancel(close=True)
        super().shutdown()

    def server_close(self):
        self.power.cancel(close=True)
        super().server_close()

    def open_panel(self):
        # Wait for the newly launched page to authenticate and render its title.
        if not self.panel_seen.is_set() and time.monotonic() < self.opening_until:
            return
        if self.panel_seen.is_set() and os.name == "nt":
            if tray.focus_panel(f"Codex Monitor · 本地会话 ({self.server_port})"):
                return
        if self.desktop and self.desktop.stop.is_set():
            return
        self.panel_seen.clear()
        self.opening_until = time.monotonic() + 8
        try:
            launch_browser()
        except Exception:
            self.opening_until = 0
            raise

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
    required = [name for name, _ in PUBLIC_ASSETS.values()]
    required.extend(f"tray-{key}.ico" for key in tray.BADGES)
    if not all((ASSETS / name).is_file() for name in required):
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
        if os.name == "nt":
            server.desktop = tray.Desktop(
                ASSETS,
                TICKET_DIR / f"muted-{PORT}",
                current_status,
                server.open_panel,
                server.shutdown,
            )
            server.desktop.power = server.power
            server.desktop.start()
        try:
            if not options.silent:
                server.open_panel()
            threading.Thread(target=gpu_loop, daemon=True).start()
            server.serve_forever()
        finally:
            server.power.cancel(close=True)
            if server.desktop:
                server.desktop.close()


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
