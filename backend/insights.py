"""Local evidence and network analysis. No raw message text is retained."""

import json
import hashlib
import sqlite3
from contextlib import closing
import re
from collections import Counter, defaultdict
from datetime import datetime

WAIT = {
    "request_user_input",
    "exec_approval_request",
    "apply_patch_approval_request",
    "request_permissions",
    "elicitation_request",
    "request_user_input_async",
    "waiting_on_approval",
    "waiting_on_user_input",
}
CALLS = {
    "function_call",
    "custom_tool_call",
    "local_shell_call",
    "exec_command_begin",
    "mcp_tool_call_begin",
    "patch_apply_begin",
}
OUTPUTS = {
    "function_call_output",
    "custom_tool_call_output",
    "exec_command_end",
    "mcp_tool_call_end",
    "patch_apply_end",
    "user_input_response",
    "approval_response",
}
TOOLS = {
    "CommandExecution",
    "McpToolCall",
    "FileChange",
    "DynamicToolCall",
    "WebSearch",
}
END = {
    "task_complete": "done",
    "turn_aborted": "stop",
    "turn_interrupted": "stop",
    "turn_failed": "failed",
    "task_failed": "failed",
}
EXPLAIN = {
    "busy": "本轮已开始，尚未收到结束事件",
    "tool": "检测到未返回的工具调用，关联 Codex 进程仍在",
    "waiting": "检测到待回复或待审批请求，尚未收到返回",
    "retry": "检测到请求重试，尚未看到后续进展",
    "quiet": "超过 180 秒未见有效活动，无法确认当前进度",
    "recent": "近期有活动，缺少完整的任务或进程信息",
    "offline": "缺少可核对的运行中进程或任务记录",
    "failed": "出现错误事件或请求失败日志",
    "stop": "检测到本轮中断事件",
    "done": "检测到本轮正常结束事件",
    "archived": "本地会话库已标记归档",
}


def earlier_start(path, tail_start, last):
    """Look for a spilled start marker in a bounded prefix of a long live turn."""
    if path.suffix != ".jsonl" or not tail_start or not last:
        return None
    with path.open("rb") as fp:
        fp.seek(max(0, tail_start - 16 * 1024 * 1024))
        prefix = fp.read(tail_start - fp.tell())
    for line in reversed(prefix.splitlines()):
        if b'"event_msg"' not in line[:220]:
            continue
        if not any(
            marker in line[:480]
            for marker in (
                b'"task_started"',
                b'"task_complete"',
                b'"turn_aborted"',
                b'"turn_failed"',
            )
        ):
            continue
        try:
            rec = json.loads(line)
            if rec["type"] != "event_msg":
                continue
            kind = rec["payload"]["type"]
            if kind in END:
                break
            if kind == "task_started":
                stamp = int(datetime.fromisoformat(rec["timestamp"]).timestamp())
                return stamp if stamp <= last else None
        except (
            TypeError,
            KeyError,
            ValueError,
            OverflowError,
            OSError,
            RecursionError,
        ):
            break
    return None


def event_kind(payload):
    """Classify only explicit retry/terminal signals for display and shutdown."""
    kind = payload["type"]
    retry = payload.get("will_retry", payload.get("willRetry"))
    if retry is True:
        return "retrying"
    if kind in ("error", "stream_error"):
        info = payload.get("codex_error_info", payload.get("codexErrorInfo"))
        exhausted = (
            "response_too_many_failed_attempts",
            "responseTooManyFailedAttempts",
        )
        if (
            retry is False
            or (isinstance(info, dict) and any(k in info for k in exhausted))
            or info in exhausted
        ):
            return "task_failed"
        return "retrying" if kind == "stream_error" else "error"
    if kind == "turn_interrupted":
        return "turn_aborted"
    if kind == "turn_failed":
        return "task_failed"
    return kind


def activity(data):
    """Fold the bounded tail in file order and discard all text and call IDs."""
    start = last = end = duration = None
    pending = {}
    signal = ""
    for line in data.splitlines():
        try:
            rec = json.loads(line)
            if rec["type"] not in ("event_msg", "response_item"):
                continue
            p = rec["payload"]
            kind = event_kind(p)
            if not isinstance(kind, str):
                continue
            at = datetime.fromisoformat(rec["timestamp"]).timestamp()
            item = p.get("item")
            if not isinstance(item, dict):
                item = {}
            item_type = item.get("type")
            ident = str(
                p.get("call_id")
                or p.get("callId")
                or item.get("id")
                or p.get("request_id")
                or p.get("id")
                or "_"
            )
            if (
                kind == "task_started"
                or (
                    kind == "user_message"
                    or (kind == "item_completed" and item_type == "UserMessage")
                )
                and (end or not start)
            ):
                start = at
                end = duration = None
                pending.clear()
                signal = "busy"
            elif kind in END:
                signal = "failed" if p.get("error") else END.get(kind, "failed")
                pending.clear()
                end = at
                ms = p.get("duration_ms")
                duration = int(ms / 1000) if type(ms) is int and ms >= 0 else None
                if (
                    type(p.get("started_at")) in (float, int)
                    and 0 < p["started_at"] <= at
                ):
                    start = int(p["started_at"])
                elif duration is not None:
                    start = at - duration
            elif kind == "retrying":
                if end:
                    start = end = duration = None
                signal = "retry"
            elif kind == "error":
                signal = "failed"
            elif (
                kind in CALLS
                or kind in WAIT
                or (kind == "item_started" and item_type in TOOLS)
            ):
                if end:
                    start = end = duration = None
                    pending.clear()
                name = str(p.get("name", "")).split(".")[-1]
                wait = kind in WAIT or name in WAIT
                pending[ident] = ("waiting" if wait else "tool", at)
                signal = "busy"
            elif kind in OUTPUTS or (kind == "item_completed" and item_type in TOOLS):
                if end:
                    continue
                pending.pop(ident, None)
                signal = "busy"
            elif kind in (
                "agent_message",
                "reasoning",
                "token_count",
                "item_completed",
                "user_message",
            ):
                if end:
                    continue
                if kind == "user_message" or item_type == "UserMessage":
                    pending = {k: v for k, v in pending.items() if v[0] != "waiting"}
                if kind == "token_count" and signal in ("retry", "failed"):
                    continue
                signal = "busy"
            else:
                continue
            last = at
        except (
            TypeError,
            KeyError,
            ValueError,
            OverflowError,
            OSError,
            RecursionError,
        ):
            continue
    waits = [at for state, at in pending.values() if state == "waiting"]
    tools = [at for state, at in pending.values() if state == "tool"]
    if signal == "busy" and pending:
        signal = "waiting" if waits else "tool"
    return dict(
        start=start,
        last=last,
        end=end,
        duration=duration,
        signal=signal,
        tools=len(tools),
        requests=len(waits),
        pendingSince=min(waits or tools, default=None),
    )


def describe(info, fallback, live, retries, failure, now):
    start, last, end, signal = (info.get(k) for k in ("start", "last", "end", "signal"))
    recent_retry = retries[-1][0] if retries else 0
    status = fallback
    activity_at = max(last or 0, recent_retry, failure or 0)
    if (failure or 0) > max(last or 0, recent_retry) and signal not in ("stop",):
        status = "failed"
        end = failure
    elif recent_retry > max(last or 0, failure or 0):
        status = "retry" if now - recent_retry <= 180 else "quiet"
        if end and end < recent_retry:
            end = start = None
    elif signal in ("done", "stop", "failed"):
        status = signal
        if status == "failed":
            end = last
    elif signal == "retry":
        status = "retry" if now - last <= 180 else "quiet"
    elif signal == "waiting" and (live or now - last <= 180):
        status = signal
    elif signal == "tool" and live:
        status = signal
    elif last and now - last > 180:
        status = "quiet"
    elif signal and live:
        status = "busy"
    elif signal:
        status = "recent"
    duration = info.get("duration") if end and end == info.get("end") else None
    if duration is None and start:
        duration = max(0, (end or now) - start)
    return status, dict(
        started=start,
        elapsed=int(duration) if duration is not None else None,
        activity=int(activity_at) or None,
        pendingSince=(
            info.get("pendingSince") if status in ("waiting", "tool") else None
        ),
        tools=info.get("tools", 0),
        requests=info.get("requests", 0),
        evidence=EXPLAIN[status],
    )


GAP = 120
DAY = 86400
CODE = re.compile(
    r'(?:http_status_code=|unexpected status\s*[:=]?\s*|HTTP\s+)[ "\x27]*(\d{3})', re.I
)
TIMEOUT = re.compile(r"time[ _-]?out|timed out|deadline exceeded|超时", re.I)


# Labels, never raw error strings, are shared with the chart and session details.
ERROR_KIND = re.compile(r"""\berror_kind["']?\s*[:=]\s*["']?([a-zA-Z0-9_-]{1,64})""", re.I)
HTTP_STATUS = re.compile(r"""\bhttp_status_code["']?\s*[:=]\s*["']?([1-5][0-9]{2})\b""", re.I)
CONNECTION_ERRORS = (
    ("域名解析失败", re.compile(r"dns error|failed to lookup address|name resolution", re.I)),
    ("连接中断", re.compile(r"stream disconnected|connection reset|broken pipe", re.I)),
    ("连接失败", re.compile(r"connection refused|failed to connect|connect error", re.I)),
)
RETRY_ERRORS = (
    ("域名解析失败", re.compile(r"\bdns\b|dns_error|no such host|getaddrinfo", re.I)),
    ("TLS 握手失败", re.compile(r"(?:ssl|tls)[_ ](?:handshake|error)|certificate verify failed", re.I)),
    ("连接中断", re.compile(r"connection[_ ](?:closed|aborted|reset)|unexpected eof|stream closed", re.I)),
    ("连接失败", re.compile(r"connect(?:ion)?_(?:error|failed)|connection_refused|network (?:is )?unreachable|no route to host", re.I)),
    ("请求限流", re.compile(r"rate[_ -]?limit(?:ed| exceeded)?\b|too many requests", re.I)),
    ("流式响应异常", re.compile(r"stream (?:ended|error|failed|interrupted)|incomplete stream", re.I)),
)


def signal_reason(msg):
    code = CODE.search(msg)
    if code:
        return code[1]
    if TIMEOUT.search(msg):
        return "超时"
    for label, pattern in CONNECTION_ERRORS:
        if pattern.search(msg):
            return label
    return "其他"


def retry_reason(msg):
    """One reason per retry. A generic stream error does not prove a network fault."""
    code = HTTP_STATUS.search(msg)
    if code:
        return code[1]
    reason = signal_reason(msg)
    if reason != "其他":
        return reason
    for label, pattern in RETRY_ERRORS:
        if pattern.search(msg):
            return label
    kind = ERROR_KIND.search(msg)
    if kind:
        key = kind[1].lower()
        if key in {"stream", "stream_error", "stream_disconnected"}:
            return "流式响应异常"
        if key in {"network", "network_error", "transport", "transport_error"}:
            return "网络传输异常"
    return "其他"


def observations(conn, previous, now, days=7):
    """Incremental log projection. No request bodies or URLs leave this function."""
    limit = conn.execute("select coalesce(max(id),0) from logs").fetchone()[0]
    since = now - days * DAY
    offset, seen = previous
    if limit < offset:
        offset, seen = 0, []
    seen = [e for e in seen if e[0] >= since]
    nanos = (
        "coalesce(ts_nanos,0)"
        if any(r[1] == "ts_nanos" for r in conn.execute("pragma table_info(logs)"))
        else "0"
    )
    for tid, ts, target, msg, fraction in conn.execute(
        f"""
      select thread_id,ts,target,substr(feedback_log_body,-900),{nanos}
      from logs where id>? and id<=? and ts>=? and thread_id is not null
      and (target='codex_core::responses_retry' or
      (target='codex_core::session::turn' and level in ('WARN','ERROR'))) order by id
    """,
        (offset, limit, since),
    ):
        retry = target.endswith("responses_retry")
        msg = msg or ""
        reason = retry_reason(msg) if retry else signal_reason(msg)
        if retry or reason != "其他":
            seen.append((ts + fraction / 1e9, tid, reason, retry))
    return limit, seen


def journal(path, rows, signals, now, read_completions):
    """Keep only anonymous incident samples and end times. Never store log text."""
    path.parent.mkdir(parents=True, exist_ok=True)
    cutoff = now - 30 * DAY
    keys = {}
    for r in rows:
        key = (r["root"], r["id"])
        keys[hashlib.sha256("/".join(key).encode()).digest()] = key
    with closing(sqlite3.connect(path, timeout=0.4)) as db:
        db.execute(
            """create table if not exists samples(
            session blob, at real, code text, retry integer, n integer,
            primary key(session,at,code,retry)) without rowid"""
        )
        old = defaultdict(Counter)
        for sid, ts, code, retry, n in db.execute(
            "select * from samples where at>=?", (cutoff,)
        ):
            if sid in keys:
                old[keys[sid]][ts, code, bool(retry)] = n
        merged = defaultdict(list)
        completed = defaultdict(list)
        additions = []
        refined = set()
        for sid, key in keys.items():
            counts = Counter(signals.get(key, ()))
            previous = old[key]
            if not counts and not previous:
                continue
            # Older builds stored some retries as "other". Reclassify only
            # previously unknown samples matched by session and exact timestamp.
            # Do not count the new label as a second retry, even across restarts.
            for (ts, code, retry), n in (counts - previous).items():
                unknown = ts, "其他", True
                if (retry and code != "其他" and cutoff <= ts <= now
                        and previous[unknown] > counts[unknown]):
                    previous[unknown] = max(counts[unknown], previous[unknown] - n)
                    refined.add((sid, ts))
            for ts in read_completions(key):
                if cutoff <= ts <= now:
                    counts[ts, "", False] = 1
            for event, n in (counts | previous).items():
                ts, code, retry = event
                if not cutoff <= ts <= now:
                    continue
                if previous[event] < n or (
                    retry and code == "其他" and (sid, ts) in refined
                ):
                    additions.append((sid, ts, code, int(retry), n))
                if code:
                    merged[key].extend([event] * n)
                else:
                    completed[key].append(ts)
        with db:
            db.execute("delete from samples where at<?", (cutoff,))
            db.executemany(
                "delete from samples where session=? and at=? and code='其他' and retry=1",
                refined,
            )
            db.executemany(
                "insert or replace into samples values(?,?,?,?,?)", additions
            )
    return merged, completed


def network(rows, signals, now, completed=None, days=7):
    """Group bursts by provider. Recovery requires a completion in an affected thread."""
    providers = defaultdict(list)
    success = defaultdict(list)
    for r in rows:
        name = r["provider"]
        if name == "—":
            name = "未识别"
        providers[name]
        key = r["root"], r["id"]
        times = (completed or {}).get(key)
        if times is None:
            times = [t for t, k in r["events"] if k == "task_complete"]
        success[name].extend((t, key) for t in times if now - days * DAY <= t <= now)
        for t, code, retry in signals.get(key, ()):
            if now - days * DAY <= t <= now:
                providers[name].append((t, key, code, retry))
    result = []
    for name, events in sorted(providers.items()):
        completions = sorted(success[name])
        by_time = sorted(events + [(t, k, "", False) for t, k in completions])
        episodes = []
        outstanding = defaultdict(set)
        pending = []
        counts = Counter()
        hours = Counter()
        bins = Counter()
        cutoff = now - DAY
        for t, key, code, retry in by_time:
            if not code:
                for index in outstanding.pop(key, ()):
                    pending[index].discard(key)
                    if not pending[index]:
                        episodes[index]["recovered"] = t
                continue
            if not episodes or not pending[-1] or t - episodes[-1]["last"] > GAP:
                episodes.append(
                    dict(
                        start=t,
                        last=t,
                        recovered=None,
                        retries=0,
                        count=0,
                        codes=Counter(),
                    )
                )
                pending.append(set())
            pending[-1].add(key)
            outstanding[key].add(len(episodes) - 1)
            e = episodes[-1]
            e["last"] = t
            e["codes"][code] += 1
            e["retries"] += int(retry)
            e["count"] += 1
            if t >= cutoff:
                counts[code] += 1
                counts["retry"] += int(retry)
            # Align to local hours even in time zones offset by half an hour.
            hour = datetime.fromtimestamp(t).replace(minute=0, second=0, microsecond=0)
            bins[int(hour.timestamp())] += 1
        for e in episodes:
            if e["start"] < now - 7 * DAY:
                continue
            hours[datetime.fromtimestamp(e["start"]).hour] += 1
        recent = [e for e in episodes if e["last"] >= cutoff]
        longest = max(
            (e["last"] - max(cutoff, e["start"]) for e in recent),
            default=0,
        )
        latest = episodes[-1] if episodes else None
        state = (
            "近期完成" if completions and completions[-1][0] >= cutoff else "暂无证据"
        )
        if recent:
            state = (
                "已恢复"
                if latest["recovered"]
                else "波动" if now - latest["last"] <= GAP else "恢复未确认"
            )
        spans = [
            e["last"] - max(cutoff, e["start"])
            for e in recent
            if e["last"] > max(cutoff, e["start"])
        ]
        result.append(
            dict(
                provider=name,
                state=state,
                retries=counts["retry"],
                codes={k: counts[k] for k in ("502", "503", "超时")},
                incidents=len(recent),
                longest=longest,
                average=round(sum(spans) / len(spans), 1) if spans else None,
                days=days,
                episodes=episodes[-100:][::-1],
                total=len(episodes),
                hours=hours,
                bins=bins,
            )
        )
    return result
