"""Read only Codex's public conversation events. Do not index tool or model inputs."""

import io
import re
import json
from pathlib import Path
from datetime import datetime
from contextlib import ExitStack

PAGE_SIZE = 30
MAX_LINE = 24 * 1024 * 1024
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


def read_log(fp, tid):
    # For old logs, fall back to explicit display events only, never response_item.
    primary, legacy = [], []
    checked = False
    skipped = 0
    seen = set()
    while True:
        line = fp.readline(MAX_LINE + 1)
        if not line:
            break
        if len(line) > MAX_LINE:
            if b'"event_msg"' in line[:200]:
                skipped += 1
            while line and not line.endswith(b"\n"):
                line = fp.readline(MAX_LINE + 1)
            continue
        if checked and b'"event_msg"' not in line[:220]:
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
        except (KeyError, ValueError, TypeError, OverflowError):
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
    with ExitStack() as stack:
        fp = stack.enter_context(path.open("rb"))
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
                    stack.enter_context(io.BufferedReader(reader)), tid
                )
            except zstandard.ZstdError:
                raise HistoryError("压缩历史文件暂时无法读取。")
        else:
            rows, skipped = read_log(fp, tid)
    return rows, skipped


def find(root, tid, stored, query):
    rows, skipped = read_all(root, tid, stored)
    count = 0
    for row in rows:
        text = row["text"]
        pos = text.casefold().find(query)
        if pos < 0:
            continue
        count += 1
        start = max(0, pos - 50)
        end = pos + len(query) + 80
        excerpt = (
            ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")
        )
    return (dict(count=count, excerpt=excerpt) if count else None), skipped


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


def load_page(root, tid, stored, params):
    query = params.get("query", "").strip().casefold()
    before = params.get("before", "")
    if len(query) > 256 or (before and not re.fullmatch(r"[0-9]{1,10}", before)):
        raise HistoryError("检索参数无效。")
    rows, skipped = read_all(root, tid, stored)
    for no, msg in enumerate(rows):
        msg["no"] = no
    matches = [
        m
        for m in rows
        if (params.get("progress") != "hide" or not m["progress"])
        and (not query or query in m["text"].casefold())
    ]
    available = [m for m in matches if not before or m["no"] < int(before)]
    page = available[-PAGE_SIZE:]
    return dict(
        messages=page,
        more=len(available) > len(page),
        total=len(rows),
        matched=len(matches),
        skipped=skipped,
    )
