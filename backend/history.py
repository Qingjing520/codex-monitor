"""Read only Codex's public conversation events. Do not index tool or model inputs."""

import io
import re
import json
import sys
import threading
import time
from collections import OrderedDict
from pathlib import Path
from datetime import datetime
from contextlib import ExitStack

PAGE_SIZE = 30
MAX_LINE = 24 * 1024 * 1024
BUFFER = 256 * 1024
# Skip only recognized non-display events in the standard compact encoding.
# Unknown layouts still follow the full JSON parser below.
NON_DISPLAY = re.compile(
    rb'^\{"timestamp":"[^"\\]*",(?:"ordinal":\d+,)?"type":"event_msg","payload":\{"type":"'
    rb"(?:token_count|task_started|task_complete|exec_command_end|exec_command_begin|"
    rb"item_started|agent_reasoning|agent_message_delta|"
    rb'item_completed",(?:"thread_id":"[^"\\]*","turn_id":"[^"\\]*",)?'
    rb'"item":\{"type":"(?:Reasoning|CommandExecution|FileChange|McpToolCall))"'
)
KEYS = re.compile(
    r"""(?i)(\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|password|passwd|secret|authorization|OPENAI_API_KEY)["']?\s*[:=]\s*["']?(?:Bearer\s+)?)[^\s"',;]+"""
)
TOKENS = re.compile(
    r"(?i)\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{15,}|github_pat_[\w]{16,}|Bearer\s+[\w.\-+/=]{12,})"
)


class HistoryError(Exception):
    pass


def sanitize(text):
    text = KEYS.sub(r"\1[已隐藏]", text)
    return TOKENS.sub("[已隐藏]", text)


def visible(item):
    kind = item.get("type")
    if kind not in ("UserMessage", "AgentMessage"):
        return
    role = "user" if kind == "UserMessage" else "assistant"
    phase = item.get("phase")
    if role == "assistant" and phase not in (None, "commentary", "final_answer"):
        return
    parts = []
    for v in item.get("content") or []:
        if not isinstance(v, dict):
            continue
        typ = v.get("type")
        if typ in ("text", "Text") and isinstance(v.get("text"), str):
            parts.append(v["text"])
        elif typ in ("image", "local_image", "localImage", "Image"):
            parts.append("〔图片附件〕")
        elif typ in ("skill", "mention"):
            parts.append(
                ("名称：" if typ == "mention" else "$") + str(v.get("name") or typ)
            )
    text = "\n".join(parts).strip()
    if text:
        return role, phase == "commentary", sanitize(text)


def read_log(fp, tid, *, is_agent=None, pulse=None):
    # For old logs, fall back to explicit display events only, never response_item.
    primary, legacy = [], []
    checked = False
    skipped = 0
    seen = set()
    scanned = 0
    while True:
        line = fp.readline(MAX_LINE + 1)
        if not line:
            break
        scanned += len(line)
        if pulse and scanned >= 2 * 1024 * 1024:
            scanned = 0
            pulse()
        if len(line) > MAX_LINE:
            if b'"event_msg"' in line[:200]:
                skipped += 1
            while line and not line.endswith(b"\n"):
                line = fp.readline(MAX_LINE + 1)
            continue
        if checked and (
            b'"event_msg"' not in line[:220]
            or (NON_DISPLAY.match(line, 0, 480) and line[-4:].rstrip().endswith(b"}}"))
        ):
            continue
        try:
            record = json.loads(line)
        except (ValueError, UnicodeError):
            if line.endswith(b"\n"):
                skipped += 1
            continue
        if not isinstance(record, dict):
            continue
        payload = record.get("payload")
        if not isinstance(payload, dict):
            continue
        if not checked:
            if record.get("type") != "session_meta" or payload.get("id") != tid:
                raise HistoryError("会话记录与所选 ID 不一致，已停止读取。")
            if is_agent and is_agent(payload):
                return None, 0
            checked = True
            continue
        if record.get("type") != "event_msg":
            continue
        k = payload.get("type")
        if k == "thread_rolled_back":
            count = payload.get("num_turns")
            if type(count) == int and count > 0:
                for log in (primary, legacy):
                    turns = [i for i, m in enumerate(log) if m["role"] == "user"]
                    if turns:
                        del log[turns[max(0, len(turns) - count)] :]
            continue
        if k == "item_completed":
            item = payload.get("item")
            if not isinstance(item, dict):
                continue
            data = visible(item)
            if not data:
                continue
            item_id = item.get("id")
            if isinstance(item_id, str) and item_id:
                if item_id in seen:
                    continue
                seen.add(item_id)
            role, progress, text = data
            log = primary
        elif k in ("user_message", "agent_message") and isinstance(
            payload.get("message"), str
        ):
            if payload.get("phase") not in (None, "commentary", "final_answer"):
                continue
            role = "user" if k == "user_message" else "assistant"
            text = sanitize(payload["message"])
            progress = payload.get("phase") == "commentary"
            log = legacy
        else:
            continue
        try:
            ts = int(datetime.fromisoformat(record["timestamp"]).timestamp())
        except (KeyError, ValueError, TypeError, OverflowError, OSError):
            ts = None
        log.append(dict(role=role, text=text, progress=progress, ts=ts))
    if not checked:
        raise HistoryError("会话文件尚未写入有效记录。")
    return primary or legacy, skipped


def rollout_path(root, tid, stored):
    path = Path(stored.removeprefix("\\\\?\\"))
    if path.suffix == ".jsonl" and not path.is_file():
        path = Path(str(path) + ".zst")
    path = path.resolve()
    if not any(
        path.is_relative_to(root / d) for d in ("sessions", "archived_sessions")
    ) or not re.fullmatch(
        r"rollout-[\dT_-]+-" + re.escape(tid) + r"\.jsonl(?:\.zst)?", path.name
    ):
        raise ValueError("未能核对会话文件路径。")
    return path


def read_all(root, tid, stored):
    try:
        path = rollout_path(root, tid, stored)
    except ValueError as exc:
        raise HistoryError("未能核对会话文件路径。") from exc
    return read_file(path, tid)


def read_file(path, tid, **options):
    with ExitStack() as stack:
        fp = stack.enter_context(path.open("rb", buffering=BUFFER))
        if path.suffix == ".zst":
            try:
                import zstandard
            except ImportError:
                raise HistoryError("当前 Python 环境缺少 zstandard，无法读取压缩记录。")
            try:
                reader = zstandard.ZstdDecompressor().stream_reader(
                    fp, read_across_frames=True
                )
                rows, skipped = read_log(
                    stack.enter_context(io.BufferedReader(reader, buffer_size=BUFFER)),
                    tid,
                    **options,
                )
            except zstandard.ZstdError:
                raise HistoryError("压缩历史文件暂时无法读取。")
        else:
            rows, skipped = read_log(fp, tid, **options)
    return rows, skipped


def find(rows, query):
    count = 0
    for row, folded in rows:
        pos = folded.find(query)
        if pos < 0:
            continue
        count += 1
        text = row["text"]
        last = pos
    if not count:
        return None
    start = max(0, last - 50)
    end = last + len(query) + 80
    excerpt = (
        ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")
    )
    return dict(count=count, excerpt=excerpt)


class SearchCache:
    """Bounded, memory-only snapshots. Never store queries, raw events or tool output."""

    def __init__(self, budget=32 * 1024 * 1024, ttl=600):
        self.budget, self.ttl = budget, ttl
        self.entries = OrderedDict()
        self.size = 0
        self.lock = threading.Lock()

    def _drop(self, key):
        self.size -= self.entries.pop(key)[1]

    def clear(self):
        """Drop the in-memory index without invalidating readers' local references."""
        with self.lock:
            size = self.size
            self.entries.clear()
            self.size = 0
            return size

    def expire(self, *, forget=None):
        with self.lock:
            cutoff = time.monotonic() - self.ttl
            while self.entries and next(iter(self.entries.values()))[0] <= cutoff:
                self._drop(next(iter(self.entries)))
            if forget:
                for key in list(self.entries):
                    if key[0] == forget:
                        self._drop(key)

    @staticmethod
    def revision(path):
        s = path.stat()
        return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns

    def get(self, path, tid, is_agent, pulse=None, *, protect_since=None):
        key = (tid, path)
        rev = self.revision(path)
        with self.lock:
            now = time.monotonic()
            if key in self.entries:
                used, size, old, rows, skipped = self.entries[key]
                if old == rev and now - used < self.ttl:
                    self.entries.move_to_end(key)
                    self.entries[key] = now, size, old, rows, skipped
                    return rows, skipped
                self._drop(key)
        # Never hold the cache lock during I/O or while sending progress.
        raw, skipped = read_file(path, tid, is_agent=is_agent, pulse=pulse)
        rows = None if raw is None else tuple((r, r["text"].casefold()) for r in raw)
        size = (
            1024
            + 4 * len(str(path))
            + sum(
                384 + sys.getsizeof(r["text"]) + sys.getsizeof(folded)
                for r, folded in rows or ()
            )
        )
        if size <= self.budget and self.revision(path) == rev:
            with self.lock:
                if key in self.entries:
                    self._drop(key)
                while self.size + size > self.budget:
                    # A large sequential scan must not evict the entire hot set
                    # with older conversations before the next search begins.
                    if (
                        protect_since is not None
                        and next(iter(self.entries.values()))[0] >= protect_since
                    ):
                        return rows, skipped
                    self._drop(next(iter(self.entries)))
                self.entries[key] = time.monotonic(), size, rev, rows, skipped
                self.size += size
        return rows, skipped


def markdown(root, tid, stored):
    rows, skipped = read_all(root, tid, stored)
    parts = ["# Codex 对话记录"]
    if skipped:
        parts.append("> 部分记录无法读取，导出可能不完整。")
    for row in rows:
        by = (
            "用户"
            if row["role"] == "user"
            else "Codex · 进度" if row["progress"] else "Codex"
        )
        stamp = ""
        if row["ts"] is not None:
            stamp = datetime.fromtimestamp(row["ts"]).strftime(" · %Y-%m-%d %H:%M:%S")
        text = row["text"]
        # Keep embedded HTML, URLs and code inert when viewed in Markdown.
        fence = "`" * max(
            3, 1 + max((len(m[0]) for m in re.finditer(r"`+", text)), default=0)
        )
        parts.append(f"## {by}{stamp}\n\n{fence}text\n{text}\n{fence}")
    return dict(markdown="\n\n".join(parts) + "\n", skipped=skipped, total=len(rows))


def load_page(root, tid, stored, params, *, cached=None):
    query = params.get("query", "").strip().casefold()
    before = params.get("before", "")
    if len(query) > 256 or (before and not re.fullmatch(r"[0-9]{1,10}", before)):
        raise HistoryError("检索参数无效。")
    if cached is None:
        raw, skipped = read_all(root, tid, stored)
        rows = [(m, m["text"].casefold() if query else "") for m in raw]
    else:
        rows, skipped = cached
    matches = [
        no
        for no, (m, folded) in enumerate(rows)
        if (params.get("progress") != "hide" or not m["progress"])
        and (not query or query in folded)
    ]
    cutoff = int(before) if before else len(rows)
    available = [no for no in matches if no < cutoff]
    page = [dict(rows[no][0], no=no) for no in available[-PAGE_SIZE:]]
    return dict(
        messages=page,
        more=len(available) > len(page),
        total=len(rows),
        matched=len(matches),
        skipped=skipped,
    )
