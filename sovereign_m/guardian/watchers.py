"""The three watchers: turn raw observations into events. Nothing here can block anything.

exec   -> cmdguard.review() verdict is RECORDED next to the exec, never enforced
net    -> allowlist match/miss; a miss is an alert
secret -> path + process only; the file is never opened by the guardian
"""
import threading
import time

from sovereign_m.guardian.redact import redact
from sovereign_m.guardian.scope import in_scope, unit_of_pid


class Dedupe:
    """Drop repeats of the same key inside a window; count what was dropped."""

    def __init__(self, window_s, now=time.monotonic):
        self.window, self.now, self.seen, self.suppressed = float(window_s), now, {}, 0
        self.lock = threading.Lock()

    def fresh(self, key):
        if self.window <= 0:
            return True
        t = self.now()
        with self.lock:
            last = self.seen.get(key)
            if last is not None and t - last < self.window:
                self.suppressed += 1
                return False
            self.seen[key] = t
            if len(self.seen) > 5000:
                for k in [k for k, v in self.seen.items() if t - v > self.window]:
                    del self.seen[k]
            return True


class ExecWatch:
    """obs: {pid, ppid, uid, comm, cmdline(str), src}. cmdguard sees the RAW command in memory only."""

    def __init__(self, emit, stats, policy, scope_patterns, review=None, unit_of=unit_of_pid, dedupe=None):
        if review is None:
            from sovereign_m.modelguard.cmdguard import review as _review   # the existing, default Python cmdguard
            review = _review
        self.emit, self.stats, self.policy, self.patterns = emit, stats, policy, list(scope_patterns)
        self.review, self.unit_of, self.dedupe = review, unit_of, dedupe or Dedupe(0)

    def observe(self, obs):
        raw = (obs.get("cmdline") or "").strip()
        if not raw:
            return None
        unit = obs.get("unit") or self.unit_of(obs.get("pid"))
        if not in_scope(unit, self.patterns):
            self.stats.bump("exec", "out_of_scope")
            return None
        try:
            d = self.review(raw, context="", policy=self.policy, log_path="")     # "" = cmdguard writes no log of its own
            verdict = {"action": d.action, "reasons": list(d.reasons), "payloads": list(d.payloads)}
        except Exception as exc:  # noqa: BLE001 - a cmdguard error is itself recorded, never raised
            verdict = {"action": "error", "reasons": [type(exc).__name__], "payloads": []}
        if not self.dedupe.fresh((obs.get("pid"), raw)):
            return None
        action = verdict["action"]
        ev = {"type": "exec", "level": "alert" if action in ("block", "error") else ("notice" if action == "ask" else "info"),
              "src": obs.get("src"), "pid": obs.get("pid"), "ppid": obs.get("ppid"), "uid": obs.get("uid"),
              "comm": obs.get("comm"), "unit": unit, "command": redact(raw), "cmdguard": verdict,
              "enforced": False}
        self.stats.record(ev)
        self.emit(ev)
        return ev


class NetWatch:
    """obs: {pid, comm, ip, port, family, src}. Outbound TCP connects; a miss is an alert, never a drop."""

    def __init__(self, emit, stats, allowlist, unit_of=unit_of_pid, dedupe=None):
        self.emit, self.stats, self.allow, self.unit_of, self.dedupe = emit, stats, allowlist, unit_of, dedupe or Dedupe(0)

    def observe(self, obs):
        ip, port, comm = obs.get("ip"), obs.get("port"), obs.get("comm")
        unit = obs.get("unit") or (self.unit_of(obs["pid"]) if obs.get("pid") else None)
        verdict, note = self.allow.check(ip, port, comm=comm, unit=unit)
        if not self.dedupe.fresh((comm, ip, port, verdict)):
            return None
        ev = {"type": "net", "level": "alert" if verdict == "miss" else "info", "src": obs.get("src"),
              "pid": obs.get("pid"), "comm": comm, "unit": unit, "dst": ip, "port": port,
              "verdict": verdict, "rule": note, "enforced": False}
        self.stats.record(ev)
        self.emit(ev)
        return ev


class SecretWatch:
    """obs: {path, pid?, comm?, op, src}. Records the path and the process. NEVER the contents."""

    def __init__(self, emit, stats, scope_patterns, unit_of=unit_of_pid, dedupe=None):
        self.emit, self.stats, self.patterns, self.unit_of = emit, stats, list(scope_patterns), unit_of
        self.dedupe = dedupe or Dedupe(0)

    def observe(self, obs):
        path, pid = str(obs.get("path") or ""), obs.get("pid")
        comm = obs.get("comm") or "unknown"
        if not self.dedupe.fresh((pid, comm, path, obs.get("op"))):
            return None
        unit = obs.get("unit") or (self.unit_of(pid) if pid else None)
        known = in_scope(unit, self.patterns)
        ev = {"type": "secret", "level": "notice" if known else "alert", "src": obs.get("src"), "pid": pid,
              "comm": comm, "unit": unit, "path": path, "op": obs.get("op") or "open", "in_scope": known}
        self.stats.record(ev)
        self.emit(ev)
        return ev
