"""Local maintenance. Only the explicit update action contacts GitHub."""

import collections
import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import urllib.request
from pathlib import Path

VERSION = "2.2.0"
REPO = "Qingjing520/codex-monitor"
MAX_CONFIG = 2 * 1024 * 1024
PREFS = {
    "theme": ("auto", "light", "dark"),
    "language": ("en", "zh"),
    "session-sort": ("activity-desc", "activity-asc", "tokens-desc", "tokens-asc"),
    "usage-channel": ("all", "cli", "ide", "app"),
    "chart": ("tokens", "retry"),
    "chart-period": ("15m", "1", "6", "24", "7d"),
    "group": ("on", "off"),
    "pin-order": ("on", "off"),
}
CLOCK = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d", re.ASCII)
ENTRY = re.compile(r"[a-f0-9]{24}/[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")


def require(ok):
    if not ok:
        raise ValueError("Invalid settings")


def validate(doc):
    require(
        isinstance(doc, dict)
        and set(doc) == {"schema", "settings", "library"}
        and type(doc["schema"]) is int
        and doc["schema"] == 1
    )
    settings, rows = doc["settings"], doc["library"]
    require(
        isinstance(settings, dict) and isinstance(rows, list) and len(rows) <= 20000
    )
    for k, v in settings.items():
        if k == "theme-times":
            require(
                isinstance(v, dict)
                and set(v) == {"light", "dark"}
                and v["light"] != v["dark"]
            )
            require(all(isinstance(i, str) and CLOCK.fullmatch(i) for i in v.values()))
        else:
            require(k in PREFS and v in PREFS[k])
    seen = set()
    for entry in rows:
        require(isinstance(entry, list) and len(entry) == 2)
        key, info = entry
        require(isinstance(key, str) and ENTRY.fullmatch(key) and key not in seen)
        seen.add(key)
        require(
            isinstance(info, dict) and set(info) <= {"star", "pin", "labels", "ack"}
        )
        for prop in ("star", "pin"):
            require(type(info.get(prop, False)) is bool)
        ack = info.get("ack")
        require(
            ack is None
            or (
                isinstance(ack, str)
                and re.fullmatch(
                    r"(?:failed|retry|quiet|waiting)/\d+(?:\.\d+)?/\d+(?:\.\d+)?", ack
                )
            )
        )
        labels = info.get("labels", [])
        require(isinstance(labels, list) and len(labels) <= 128)
        for label in labels:
            require(isinstance(label, dict) and set(label) == {"name", "color"})
            name = label["name"]
            require(
                isinstance(name, str)
                and 1 <= len(name) <= 80
                and name.strip()
                and name.isprintable()
            )
            require(
                isinstance(label["color"], str)
                and re.fullmatch("#[a-fA-F0-9]{6}", label["color"])
            )
    data = json.dumps(
        doc, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode()
    require(len(data) <= MAX_CONFIG)
    return data


def atomic(path, data):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as fp:
            tmp = Path(fp.name)
            fp.write(data)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def with_reviews(doc, markers):
    """Merge only the shared per-incident acknowledgements, keeping other fields."""
    remaining = markers.copy()
    rows = []
    for key, info in doc["library"]:
        updated = dict(info)
        updated.pop("ack", None)
        if key in remaining:
            updated["ack"] = remaining.pop(key)
        if updated.get("ack") or updated.get("star") or updated.get("pin") or updated.get("labels"):
            rows.append([key, updated])
    rows.extend([key, {"ack": marker}] for key, marker in remaining.items())
    return dict(doc, library=rows)


def preference_revision(doc):
    clean = with_reviews(doc or dict(schema=1, settings={}, library=[]), {})
    return hashlib.sha256(validate(clean)).hexdigest()


class Backups:
    def __init__(self, folder, port):
        self.path = folder / f"settings-{port}.json"
        self.prev = folder / f"settings-{port}.previous.json"
        self.lock = threading.RLock()

    @staticmethod
    def read(path):
        try:
            with path.open("rb") as f:
                data = f.read(MAX_CONFIG + 1)
            require(len(data) <= MAX_CONFIG)
            doc = json.loads(data)
            validate(doc)
            return doc
        except (FileNotFoundError, ValueError, RecursionError, TypeError):
            return None

    @staticmethod
    def timestamp(path):
        try:
            return int(path.stat().st_mtime)
        except OSError:
            return None

    def state(self):
        with self.lock:
            doc = self.read(self.path)
            previous = self.read(self.prev)
            return dict(
                backup=doc or previous,
                previous=previous if doc else None,
                revision=(
                    hashlib.sha256(validate(doc or previous)).hexdigest()
                    if doc or previous
                    else ""
                ),
                preferenceRevision=preference_revision(doc or previous),
                recovered=not doc and bool(previous),
                savedAt=(
                    self.timestamp(self.path if doc else self.prev)
                    if doc or previous
                    else None
                ),
                previousAt=self.timestamp(self.prev) if doc and previous else None,
            )

    def save(self, doc, revision):
        data = validate(doc)
        with self.lock:
            old = self.state()
            if old["revision"] != revision:
                return None
            if old["backup"] != doc or old["recovered"]:
                if old["backup"] and not old["recovered"]:
                    atomic(self.prev, validate(old["backup"]))
                atomic(self.path, data)
            return self.state()


def version(v):
    require(
        isinstance(v, str) and re.fullmatch(r"v?[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}", v)
    )
    return tuple(map(int, v.lstrip("v").split(".")))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def latest():
    url = f"https://api.github.com/repos/{REPO}/releases/latest"
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "Codex-Monitor",
        },
    )
    with urllib.request.build_opener(NoRedirect).open(req, timeout=9) as res:
        release = json.loads(res.read(512 * 1024))
    require(
        isinstance(release, dict)
        and release.get("draft") is False
        and release.get("prerelease") is False
    )
    tag = release.get("tag_name")
    newer = version(tag) > version(VERSION)
    return dict(
        version=VERSION,
        latest=tag,
        newer=newer,
        url=f"https://github.com/{REPO}/releases/tag/{tag}",
    )


class LogCursor:
    """Project the most recent activity per thread without rescanning all old rows."""

    def __init__(self):
        self.stores = {}
        self.delta = 0
        self.resets = 0

    def read(self, conn, path, ids, limit, fresh=False):
        def head(tid):
            row = conn.execute(
                "select ts,coalesce(ts_nanos,0),id,process_uuid from logs where thread_id=? order by ts desc,ts_nanos desc,id desc limit 1",
                (tid,),
            ).fetchone()
            return tuple(row) if row else (0, 0, 0, None)

        if fresh:
            return {k: (v[0], v[3]) for k in ids if (v := head(k))}
        stat = path.stat()
        identity = (
            stat.st_dev,
            stat.st_ino,
            stat.st_ctime_ns if os.name == "nt" else 0,
        )
        old, offset, marker, latest = self.stores.get(path, (None, 0, None, {}))

        def anchor(i):
            row = conn.execute(
                "select thread_id,ts,ts_nanos,process_uuid from logs where id=?", (i,)
            ).fetchone()
            return tuple(row) if row else None

        reset = (
            old != identity or limit < offset or (offset and marker != anchor(offset))
        )
        if reset:
            latest = {}
            self.resets += 1
        elif limit > offset:
            latest = latest.copy()
            for tid, ts, ns, i, proc in conn.execute(
                "select thread_id,ts,ts_nanos,id,process_uuid from logs where id>? and id<=? and thread_id is not null",
                (offset, limit),
            ):
                self.delta += 1
                if tid in latest and (ts, ns or 0, i) > latest[tid][:3]:
                    latest[tid] = (ts, ns or 0, i, proc)
        projected = {k: latest[k] if k in latest else head(k) for k in ids}
        self.stores[path] = (identity, limit, anchor(limit), projected)
        return {k: (v[0], v[3]) for k, v in projected.items()}


def interval(snapshot):
    if snapshot.get("warnings") or any(
        r.get("status") in {"busy", "tool", "recent", "retry", "waiting"}
        for r in snapshot["rows"]
    ):
        return 5
    return 20


def diagnostics(snapshot, desktop, cache_bytes, cursor):
    statuses = (
        "busy",
        "tool",
        "waiting",
        "retry",
        "quiet",
        "failed",
        "done",
        "stop",
        "offline",
        "archived",
        "recent",
    )
    counts = collections.Counter(r["status"] for r in snapshot["rows"])
    raw = snapshot.get("compatibility", {})
    compatibility = {
        k: raw[k]
        for k in (
            "stateSchema",
            "logSchema",
            "missingLogs",
            "unknownEvents",
            "unreadable",
        )
        if type(raw.get(k)) is int
    }
    compatibility["versions"] = [
        v
        for v in raw.get("versions", [])
        if isinstance(v, str) and re.fullmatch(r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}", v)
    ][:5]
    return dict(
        monitor=VERSION,
        python=".".join(map(str, sys.version_info[:3])),
        platform=sys.platform,
        desktop=bool(desktop),
        refreshSeconds=interval(snapshot),
        statusCounts={k: counts[k] for k in statuses},
        warningCount=len(snapshot.get("warnings", ())),
        compatibility=compatibility,
        searchCacheKiB=cache_bytes // 1024,
        logDeltaRows=cursor.delta,
        logRebuilds=cursor.resets,
    )
