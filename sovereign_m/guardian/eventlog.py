"""Append-only JSONL event log with size-capped rotation. Thread-safe. Never raises into a watcher."""
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

from sovereign_m.guardian.redact import redact

# The secret watcher may only ever emit these keys (paths and process names, never contents).
SECRET_KEYS = {"ts", "type", "level", "src", "watcher", "pid", "comm", "unit", "path", "op", "in_scope", "repeat"}


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _scrub(value, depth=0):
    if isinstance(value, str):
        return redact(value, 600)
    if isinstance(value, dict) and depth < 4:
        return {str(k)[:40]: _scrub(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)) and depth < 4:
        return [_scrub(v, depth + 1) for v in list(value)[:40]]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return redact(repr(value), 200)


def sanitize(event):
    ev = dict(event)
    ev.setdefault("ts", utc_now())
    if ev.get("type") == "secret":
        ev = {k: v for k, v in ev.items() if k in SECRET_KEYS}
    return _scrub(ev)


class EventLog:
    def __init__(self, path, max_bytes=5_000_000, keep=3):
        self.path, self.max_bytes, self.keep = Path(path), int(max_bytes), max(1, int(keep))
        self.rotations = 0
        self.lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.size = self.path.stat().st_size if self.path.exists() else 0

    def _rotate(self):
        for i in range(self.keep - 1, 0, -1):
            src = Path(f"{self.path}.{i}")
            if src.exists():
                os.replace(src, Path(f"{self.path}.{i + 1}"))
        if self.path.exists():
            os.replace(self.path, Path(f"{self.path}.1"))
        self.size = 0
        self.rotations += 1

    def write(self, event):
        try:
            line = json.dumps(sanitize(event), separators=(",", ":"), ensure_ascii=True) + "\n"
            with self.lock:
                if self.size and self.size + len(line) > self.max_bytes:
                    self._rotate()
                fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
                try:
                    os.write(fd, line.encode())
                finally:
                    os.close(fd)
                self.size += len(line)
            return True
        except Exception:  # noqa: BLE001 - logging must never take a watcher down
            return False

    def recent(self, n=50, type_=None):
        n = max(1, min(int(n), 500))
        out = []
        try:
            with self.lock, open(self.path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                fh.seek(max(0, size - 400_000))
                lines = fh.read().decode("utf-8", "replace").splitlines()
        except OSError:
            return []
        for line in reversed(lines):
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if type_ and ev.get("type") != type_:
                continue
            out.append(ev)
            if len(out) >= n:
                break
        return list(reversed(out))
