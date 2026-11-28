"""The guardian daemon: wires collectors -> watchers -> events.jsonl + status.json (+ read-only endpoint).

Collector choice per watcher: eBPF when this process has the privileges AND the tracer attaches,
otherwise the unprivileged procfs/inotify sampler. The state and the reason are shown in status.json.
Nothing here acts on what it sees.
"""
import signal
import threading
import time
from pathlib import Path

from sovereign_m.guardian import config as cfgmod
from sovereign_m.guardian import ebpf, procfs
from sovereign_m.guardian.allowlist import AllowList
from sovereign_m.guardian.eventlog import EventLog
from sovereign_m.guardian.server import serve
from sovereign_m.guardian.status import Stats, write_status
from sovereign_m.guardian.watchers import Dedupe, ExecWatch, NetWatch, SecretWatch


class Guardian:
    def __init__(self, cfg=None, force_procfs=False, http=True, review=None):
        self.cfg = cfg or cfgmod.load()
        self.dir = Path(self.cfg["guard_dir"])
        self.dir.mkdir(parents=True, exist_ok=True)
        self.stop = threading.Event()
        self.stats = Stats(self.cfg["recent_alerts"])
        self.log = EventLog(self.dir / self.cfg["events_file"], self.cfg["event_max_bytes"], self.cfg["event_keep"])
        self.allow = AllowList(self.dir / "net-allow.yaml")
        self.allow.ensure_starter()
        self.force_procfs, self.http, self.srv = force_procfs, http, None
        self.runners, self.threads = [], []
        from sovereign_m.modelguard.cmdguard import load_policy
        policy = load_policy()                                      # existing cmdguard policy, loaded once
        d = self.cfg["dedupe_s"]
        self.dedupes = {k: Dedupe(d.get(k, 0)) for k in ("exec", "net", "secret")}
        pats = self.cfg["scope_units"]
        self.exec = ExecWatch(self.emit, self.stats, policy, pats, review=review, dedupe=self.dedupes["exec"])
        self.net = NetWatch(self.emit, self.stats, self.allow, dedupe=self.dedupes["net"])
        self.secret = SecretWatch(self.emit, self.stats, pats, dedupe=self.dedupes["secret"])

    # -- plumbing ---------------------------------------------------------------------------------
    def emit(self, ev):
        self.log.write(ev)

    def note(self, name, state, collector=None, note=None):
        self.stats.watcher(name, state, collector, note)
        self.log.write({"type": "watcher", "level": "info", "watcher": name, "state": state,
                        "collector": collector, "note": note})

    def on_error(self, name, exc):
        self.note(name.split("-")[0], "degraded", note=f"{type(exc).__name__}: {str(exc)[:120]}")

    def snapshot(self):
        return self.stats.snapshot(self.log, sum(d.suppressed for d in self.dedupes.values()))

    # -- collectors -------------------------------------------------------------------------------
    def start_collectors(self):
        priv, why = ebpf.have_privileges()
        self.stats.extra["ebpf"] = {"privileged": priv, "reason": why, "forced_procfs": self.force_procfs}
        use_ebpf = priv and not self.force_procfs
        results = {}
        if use_ebpf:
            results = self._try_ebpf()
        c = self.cfg
        hb = lambda n: (lambda: self.stats.heartbeat(n))  # noqa: E731
        if "exec" not in results:
            t = procfs.ProcExecCollector(self.exec.observe, c["exec_poll_s"], self.stop, self.on_error, hb("exec"))
            self.threads.append(t)
            results["exec"] = ("procfs", "sampled /proc scan; misses processes shorter than the poll interval"
                               + ("" if use_ebpf else f"; eBPF unavailable: {why}"))
        if "net" not in results:
            t = procfs.ProcNetCollector(self.net.observe, c["net_poll_s"], self.stop, self.on_error, hb("net"))
            self.threads.append(t)
            results["net"] = ("procfs", "sampled /proc/net/tcp; misses sub-second connects, UDP not seen"
                              + ("" if use_ebpf else f"; eBPF unavailable: {why}"))
        if "secret" not in results:
            try:
                t = procfs.SecretCollector(self.secret.observe, c["secret_dirs"], c["secret_globs"], c["secret_scan_s"],
                                           self.stop, self.on_error, hb("secret"))
                self.threads.append(t)
                results["secret"] = ("procfs-inotify", "inotify IN_OPEN + /proc fd scan; opener may be 'unknown'"
                                     + ("" if use_ebpf else f"; eBPF unavailable: {why}"))
            except OSError as exc:
                self.note("secret", "down", note=f"inotify unavailable: {exc}")
        for name, (collector, note) in results.items():
            self.note(name, "up", collector, note)
        for t in self.threads:
            t.start()

    def _try_ebpf(self):
        out = {}
        for name, mk in (("exec", self._ebpf_exec), ("net", self._ebpf_net), ("secret", self._ebpf_secret)):
            try:
                r = mk()
            except Exception as exc:  # noqa: BLE001
                self.note(name, "degraded", note=f"eBPF start failed: {exc}")
                continue
            if r is None:
                continue
            ok, reason, runner = r
            if ok:
                self.runners.append(runner)
                out[name] = ("ebpf", "bcc/bpftrace tracer attached (UNVERIFIED by the author)")
            else:
                self.note(name, "degraded", note=f"eBPF tracer did not attach ({reason}); using procfs")
        return out

    def _parser_handler(self, to_obs, observe):
        p = ebpf.ColumnParser()

        def h(line):
            row = p.feed(line)
            if row:
                obs = to_obs(row)
                if obs:
                    observe(obs)
        return h

    def _ebpf_exec(self):
        r = ebpf.Runner([ebpf.TOOLS["exec"], "-U"], self._parser_handler(ebpf.exec_obs, self.exec.observe), name="exec-ebpf")
        ok, why = r.start()
        return ok, why, r

    def _ebpf_net(self):
        r = ebpf.Runner([ebpf.TOOLS["net"], "-U"], self._parser_handler(ebpf.net_obs, self.net.observe), name="net-ebpf")
        ok, why = r.start()
        return ok, why, r

    def _ebpf_secret(self):
        import os
        from sovereign_m.guardian.config import home_path
        prefixes = [home_path(d).rstrip("/") + "/" for d in self.cfg["secret_dirs"]] + \
                   sorted({os.path.dirname(home_path(g)).split("*")[0] for g in self.cfg["secret_globs"]})
        script = ebpf.bpftrace_secret_script(prefixes, os.getuid())
        import fnmatch
        dirs = [os.path.realpath(home_path(d)) for d in self.cfg["secret_dirs"]]
        globs = [home_path(g) for g in self.cfg["secret_globs"]]

        def handle(line):
            obs = ebpf.secret_obs(line)
            if obs and (any(obs["path"] == d or obs["path"].startswith(d + "/") for d in dirs)
                        or any(fnmatch.fnmatchcase(obs["path"], g) for g in globs)):
                self.secret.observe(obs)
        r = ebpf.Runner(["bpftrace", "-e", script], handle, env={"BPFTRACE_STRLEN": "200"}, name="secret-ebpf")
        ok, why = r.start()
        return ok, why, r

    # -- run ----------------------------------------------------------------------------------------
    def _status_loop(self):
        n = 0
        while not self.stop.wait(self.cfg["status_every_s"]):
            n += 1
            if n % max(1, int(self.cfg["host_refresh_s"] / self.cfg["status_every_s"])) == 1:
                try:
                    self.allow.refresh_hosts()
                except Exception:  # noqa: BLE001
                    pass
            write_status(self.dir / "status.json", self.snapshot())

    def run(self, duration=None):
        self.note("guardian", "up", note="observe-only; nothing is blocked, killed or dropped")
        if self.http:
            try:
                self.srv = serve(self.snapshot, self.log, self.cfg["http_host"], int(self.cfg["http_port"]),
                                 self.cfg["http_allow_origin"])
                self.stats.extra["endpoint"] = f"http://{self.cfg['http_host']}:{self.cfg['http_port']}/ (GET only)"
            except OSError as exc:
                self.stats.extra["endpoint"] = f"not started: {exc}"
        self.start_collectors()
        write_status(self.dir / "status.json", self.snapshot())
        threading.Thread(target=self._status_loop, name="status", daemon=True).start()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, lambda *_: self.stop.set())
            except ValueError:
                pass                                                # not the main thread (tests)
        self.stop.wait(duration)
        self.shutdown()

    def shutdown(self):
        self.stop.set()
        for r in self.runners:
            r.stop()
        if self.srv:
            self.srv.shutdown()
        self.note("guardian", "down", note="stopped")
        write_status(self.dir / "status.json", self.snapshot())
