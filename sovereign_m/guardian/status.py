"""Rolling status (counts by type, last N alerts, watcher up/down) -> status.json, atomically."""
import json
import os
import threading
import time
from collections import deque
from pathlib import Path

from sovereign_m.guardian.eventlog import utc_now


class Stats:
    def __init__(self, recent=25):
        self.lock = threading.Lock()
        self.t0 = time.time()
        self.started = utc_now()
        self.counts = {"exec": {"total": 0, "by_action": {}, "out_of_scope": 0},
                       "net": {"total": 0, "match": 0, "miss": 0},
                       "secret": {"total": 0, "alert": 0, "notice": 0}}
        self.alerts = deque(maxlen=int(recent))
        self.watchers = {}
        self.extra = {}

    def bump(self, kind, key, n=1):
        with self.lock:
            self.counts[kind][key] = self.counts[kind].get(key, 0) + n

    def record(self, ev):
        with self.lock:
            t = ev["type"]
            c = self.counts[t]
            c["total"] += 1
            if t == "exec":
                a = ev["cmdguard"]["action"]
                c["by_action"][a] = c["by_action"].get(a, 0) + 1
            elif t == "net":
                c[ev["verdict"]] += 1
            elif t == "secret":
                c[ev["level"]] = c.get(ev["level"], 0) + 1
            w = self.watchers.setdefault(t, {})
            w["events"] = w.get("events", 0) + 1
            w["last_event"] = ev.get("ts") or utc_now()
            if ev.get("level") == "alert":
                w["alerts"] = w.get("alerts", 0) + 1
                self.alerts.append({k: ev.get(k) for k in ("ts", "type", "level", "comm", "unit", "pid", "command", "cmdguard",
                                                           "dst", "port", "verdict", "path", "op") if ev.get(k) is not None})

    def watcher(self, name, state, collector=None, note=None):
        with self.lock:
            w = self.watchers.setdefault(name, {})
            w.update(state=state, since=utc_now())
            if collector is not None:
                w["collector"] = collector
            if note is not None:
                w["note"] = note

    def heartbeat(self, name):
        with self.lock:
            self.watchers.setdefault(name, {})["heartbeat"] = utc_now()

    def snapshot(self, log=None, suppressed=None):
        with self.lock:
            snap = {"generated": utc_now(), "mode": "observe-only", "enforces": False,
                    "uptime_s": round(time.time() - self.t0, 1), "started": self.started, "pid": os.getpid(),
                    "watchers": json.loads(json.dumps(self.watchers)), "counts": json.loads(json.dumps(self.counts)),
                    "recent_alerts": list(self.alerts)}
            snap.update(self.extra)
        if log is not None:
            snap["events_file"] = {"path": str(log.path), "size": log.size, "rotations": log.rotations,
                                   "max_bytes": log.max_bytes}
        if suppressed is not None:
            snap["duplicates_suppressed"] = suppressed
        return snap


def write_status(path, snap):
    path = Path(path)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(snap, indent=1))
    os.replace(tmp, path)
