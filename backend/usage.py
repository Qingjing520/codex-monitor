"""Local Codex usage counters. Retain numbers, never messages or raw records."""

import hashlib
import io
import json
import re
import time
from bisect import bisect_right
from datetime import datetime, timedelta
from typing import NamedTuple

import zstandard

FIELDS = (
    "total_tokens",
    "input_tokens",
    "output_tokens",
    "cached_input_tokens",
    "reasoning_output_tokens",
)
LABELS = ("total", "input", "output", "cached", "reasoning")
ZERO = (0,) * len(FIELDS)
WINDOWS = {"day": 86400, "week": 7 * 86400, "year": 365 * 86400}
# Period -> (number of columns, seconds per column), oldest first.
BARS = {"15m": (30, 30), "1": (36, 100), "6": (36, 600), "24": (36, 2400)}
MAX_RECORD = 256 * 1024


def number(value):
    return value if type(value) is int and 0 <= value < 2**53 else None


def counters(raw):
    if not isinstance(raw, dict):
        return None
    values = tuple(number(raw.get(k)) for k in FIELDS)
    if values[0] is not None:
        return values
    if None not in values[1:3]:
        return (values[1] + values[2], *values[1:])
    return None


def combine(a, b, sign=1):
    return tuple(
        x + sign * y if x is not None and y is not None and x + sign * y >= 0 else None
        for x, y in zip(a, b)
    )


def public(values):
    return dict(zip(LABELS, values)) if values is not None else None


def add_usage(item, values, agent):
    for k, n in zip(LABELS, values):
        if n is None:
            item[k] = None
        elif item[k] is not None:
            item[k] += n
    if agent:
        item["agent"] += values[0]


def timestamp(value):
    try:
        return datetime.fromisoformat(value).timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


CHANNEL_LABELS = {"cli": "CLI", "app": "App", "ide": "IDE", "other": "未识别"}
IDE_MARKERS = {"ide", "vscode", "cursor", "windsurf", "jetbrains", "xcode"}


class Origin(NamedTuple):
    channel: str = "other"
    agent: bool = False
    parent: str | None = None
    fork_build: str | None = None


def origin(source, originator=None, parent=None):
    """Extract only channel and ancestry from a DB source or a rollout header."""
    if isinstance(source, str) and source.lstrip().startswith("{"):
        try:
            source = json.loads(source)
        except (ValueError, RecursionError):
            source = "unknown"
    kind = source.lower() if isinstance(source, str) else ""
    client = originator.lower() if isinstance(originator, str) else ""
    agent = kind.startswith("subagent")
    if isinstance(source, dict) and "subagent" in source:
        agent = True
        info = source["subagent"]
        spawn = info.get("thread_spawn") if isinstance(info, dict) else None
        if not parent and isinstance(spawn, dict):
            parent = spawn.get("parent_thread_id")
    if kind in ("cli", "exec"):
        channel = "cli"
    elif kind in ("desktop", "app") or "desktop" in client:
        channel = "app"
    elif client in ("codex-tui", "codex_cli_rs", "codex-cli"):
        channel = "cli"
    elif (
        (kind in IDE_MARKERS and kind != "vscode")
        or IDE_MARKERS.intersection(re.split("[^a-z0-9]+", client))
        or "visual studio code" in client
    ):
        channel = "ide"
    else:
        # Both the desktop app and editor extensions can set source=vscode.
        channel = "other"
    return Origin(channel, agent, parent if agent and isinstance(parent, str) else None)


def merge_origin(db, header, desktop_builds=()):
    """A desktop fork can retain the parent's terminal client in both records."""
    channel = header.channel if header.channel != "other" else db.channel
    if header.fork_build:
        if db.channel in ("app", "ide"):
            channel = db.channel
        elif header.fork_build in desktop_builds:
            channel = "app"
    return Origin(
        channel,
        header.agent or db.agent,
        header.parent or db.parent,
    )


observed_versions = set()


def read_header(fp, tid):
    meta = json.loads(fp.readline(16 * 1024 * 1024 + 1))
    if not isinstance(meta, dict) or meta.get("type") != "session_meta":
        raise ValueError("Invalid session header")
    payload = meta.get("payload")
    if not isinstance(payload, dict) or payload.get("id") != tid:
        raise ValueError("Session does not match")
    cli_version = payload.get("cli_version")
    if isinstance(cli_version, str) and re.fullmatch(
        r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}", cli_version
    ):
        observed_versions.add(cli_version)
    source = origin(
        payload.get("source"),
        payload.get("originator"),
        payload.get("parent_thread_id"),
    )
    if (
        payload.get("forked_from_id")
        and payload.get("source") == "vscode"
        and source.channel == "cli"
        and isinstance(cli_version, str)
        and 0 < len(cli_version) <= 64
    ):
        source = source._replace(fork_build=cli_version)
    created = None
    if payload.get("forked_from_id") or payload.get("parent_thread_id"):
        created = timestamp(payload.get("timestamp"))
    return source, created


def file_origin(path, tid, *, strict=False):
    """Read just the header of an approved path without waiting for a usage scan."""
    try:
        with path.open("rb") as fp:
            if path.suffix == ".zst":
                with zstandard.ZstdDecompressor().stream_reader(
                    fp, read_across_frames=True
                ) as reader:
                    with io.BufferedReader(reader) as data:
                        return read_header(data, tid)[0]
            return read_header(fp, tid)[0]
    except (OSError, ValueError, RuntimeError, zstandard.ZstdError):
        if strict:
            raise
        return Origin()


def resolve_channels(sources):
    """Follow nested agents after deduplication, independent of DB row order."""
    channels = {}
    for tid in sources:
        chain = set()
        while tid not in channels:
            if tid in chain:
                channel = "other"
                break
            chain.add(tid)
            src = sources[tid]
            if src.parent not in sources:
                channel = src.channel
                break
            tid = src.parent
        else:
            channel = channels[tid]
        for member in chain:
            channels[member] = channel
    return channels


class Series:
    def __init__(self):
        self.origin = Origin()
        self.previous = ZERO
        self.total = ZERO
        self.last = self.at = self.created = None
        self.partial = False
        self.events = []
        self.completions = []

    def observe(self, info, at):
        current = counters(info.get("total_token_usage"))
        recent = counters(info.get("last_token_usage"))
        if current is None:
            if recent and recent[0]:
                self.partial = True
            return
        # Updates to rate limits or context size often repeat the same usage.
        if current[0] == self.previous[0]:
            return
        prior = self.previous
        self.previous = current
        if at is not None and self.created is not None and at < self.created:
            # A fork may contain a copy of the parent's earlier events.
            return
        if current[0] < prior[0]:
            self.partial = True
            prior = ZERO
        if not current[0]:
            # An empty counter after a reset is not a new model call.
            return
        delta = combine(current, prior, -1)
        if recent and recent[0] == delta[0]:
            # Keep the additional fields even after a counter format change.
            delta = tuple(x if x is not None else y for x, y in zip(delta, recent))
        self.total = combine(self.total, delta)
        # A gap can represent several calls. Never put an entire lifetime
        # counter into the period of its last call just because the file changed.
        if recent and 0 < recent[0] < delta[0]:
            self.partial = True
            delta = recent
        self.last = recent if recent and recent[0] == delta[0] else None
        self.at = at
        if at is None:
            self.partial = True
        else:
            self.events.append((at, delta))

    def scan(self, fp, tid, initial):
        if initial:
            self.origin, self.created = read_header(fp, tid)
        complete = True
        while line := fp.readline(MAX_RECORD):
            complete = line.endswith(b"\n")
            candidate = (
                b'"token_count"' in line[:512] or b'"task_complete"' in line[:512]
            )
            if len(line) == MAX_RECORD and not complete:
                while line and not line.endswith(b"\n"):
                    line = fp.readline(MAX_RECORD)
                complete = line.endswith(b"\n")
                if candidate:
                    self.partial = True
                continue
            if not candidate:
                continue
            try:
                rec = json.loads(line)
                if not isinstance(rec, dict) or rec.get("type") != "event_msg":
                    continue
                payload = rec.get("payload")
                if isinstance(payload, dict) and payload.get("type") == "task_complete":
                    at = timestamp(rec.get("timestamp"))
                    if (
                        complete
                        and at is not None
                        and not payload.get("error")
                        and not (payload.get("will_retry") or payload.get("willRetry"))
                        and (self.created is None or at >= self.created)
                    ):
                        self.completions.append(at)
                    continue
                if (
                    not isinstance(payload, dict)
                    or payload.get("type") != "token_count"
                ):
                    continue
                info = payload.get("info")
                if isinstance(info, dict):
                    self.observe(info, timestamp(rec.get("timestamp")))
            except (ValueError, RecursionError):
                self.partial = True
        return complete


def signature(fp, end):
    start = max(0, end - 512)
    fp.seek(start)
    return hashlib.sha256(fp.read(end - start)).digest()


class UsageIndex:
    """Cache each log by identity and revision. Append-only JSONL reads use a checkpoint."""

    def __init__(self):
        self.cache = {}

    def read(self, path, tid):
        stat = path.stat()
        revision = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
        old = self.cache.get(path)
        if old and old[0] == revision:
            return old[2]
        series = Series()
        checkpoint = None
        with path.open("rb") as fp:
            if path.suffix == ".zst":
                with zstandard.ZstdDecompressor().stream_reader(
                    fp, read_across_frames=True
                ) as reader:
                    with io.BufferedReader(reader) as data:
                        series.scan(data, tid, True)
            else:
                append = False
                if (
                    old
                    and old[1]
                    and old[0][0] == stat.st_ino
                    and stat.st_size > old[0][1]
                ):
                    offset = old[0][1]
                    if signature(fp, offset) == old[1]:
                        # Discard the checkpoint on any failure while processing new lines.
                        series = self.cache.pop(path)[2]
                        append = True
                if not append:
                    fp.seek(0)
                if series.scan(fp, tid, not append) and fp.tell() == stat.st_size:
                    checkpoint = signature(fp, stat.st_size)
        self.cache[path] = (revision, checkpoint, series)
        return series

    def report(self, records, resolve, now=None, *, desktop_builds=None):
        """records are trusted local DB tuples, never supplied by a browser."""
        rows = {}
        seen = set()
        unique = {}
        for root, store, tid, stored, db_origin, archived, db_total in records:
            usage = path = None
            if stored:
                try:
                    path = resolve(root, tid, stored)
                    seen.add(path)
                    usage = self.read(path, tid)
                except (
                    OSError,
                    ValueError,
                    RuntimeError,
                    zstandard.ZstdError,
                ):
                    pass
            stats = usage or Series()
            total = stats.total if stats.total[0] else None
            partial = stats.partial
            if total is None and number(db_total):
                # Lifetime-only fallback has no timestamp. It cannot populate a window.
                total = (db_total, None, None, None, None)
                partial = True
            header = stats.origin
            if usage is None and path is not None:
                # A damaged tail can still leave a valid, identifiable header.
                header = file_origin(path, tid)
            source = merge_origin(db_origin, header, (desktop_builds or {}).get(store, ()))
            if not source.agent:
                rows[store + "/" + tid] = dict(
                    channel=source.channel,
                    total=public(total),
                    last=public(stats.last),
                    at=int(stats.at) if stats.at is not None else None,
                    partial=partial,
                )
            # Two configured homes can contain the very same session ID.
            rank = (
                stats.total[0],
                len(stats.events),
                bool(total),
                source.channel != "other",
            )
            if tid not in unique or rank > unique[tid][0]:
                unique[tid] = (rank, stats, source, archived, partial)
        self.cache = {p: v for p, v in self.cache.items() if p in seen}
        if now is None:
            now = time.time()
        sources = {tid: row[2] for tid, row in unique.items()}
        channels = resolve_channels(sources)
        groups = {name: [] for name in CHANNEL_LABELS}
        for tid, row in unique.items():
            groups[channels[tid]].append(row)
        # Channel filtering never reopens logs. Every view uses the same cutoff.
        result = summarize(unique.values(), now)
        result["channels"] = {k: summarize(group, now) for k, group in groups.items()}
        result["rows"] = rows
        return result


def summarize(records, now):
    summary = {name: dict(public(ZERO), agent=0) for name in WINDOWS}
    trend = {
        period: [dict(public(ZERO), agent=0) for _ in range(count)]
        for period, (count, _) in BARS.items()
    }
    # Calendar days (including today) differ from a rolling 168-hour sum.
    # Resolve each local midnight separately, including across DST changes.
    midnight = datetime.fromtimestamp(now).replace(
        hour=0, minute=0, second=0, microsecond=0, fold=0
    )
    starts = [int((midnight - timedelta(days=i)).timestamp()) for i in range(6, -1, -1)]
    daily = [dict(public(ZERO), agent=0, start=t) for t in starts]
    trend["7d"] = daily
    latest = None
    agents = archived = missing = partial = 0
    for _, stats, source, archive, incomplete in records:
        agent = source.agent
        agents += int(agent)
        archived += int(archive)
        if not stats.events:
            missing += 1
        elif incomplete:
            partial += 1
        for at, values in stats.events:
            age = now - at
            if age < 0 or age >= WINDOWS["year"]:
                continue
            if latest is None or at > latest[0]:
                latest = (at, values[0])
            for name, duration in WINDOWS.items():
                if age >= duration:
                    continue
                add_usage(summary[name], values, agent)
            if at >= starts[0]:
                add_usage(daily[bisect_right(starts, at) - 1], values, agent)
            if age < WINDOWS["day"]:
                # Right-closed intervals (start, end] match the rolling totals.
                for period, (count, step) in BARS.items():
                    offset = int(age // step)
                    if offset < count:
                        add_usage(trend[period][-1 - offset], values, agent)
    return dict(
        now=int(now),
        latest=dict(at=int(latest[0]), total=latest[1]) if latest else None,
        summary=summary,
        trend=trend,
        sessions=len(records),
        agents=agents,
        archived=archived,
        missing=missing,
        partial=partial,
    )
