"""eBPF collectors (tier 1): thin wrappers around the INSTALLED bcc tools and one bpftrace probe.

RUNTIME STATUS: UNVERIFIED by the author. Loading eBPF needs root or CAP_BPF + CAP_PERFMON, and the build
session had neither (kernel.perf_event_paranoid=4, tracefs is root-only, sudo needs a password). The parsers
below are unit-tested against synthetic lines; the tools themselves have not been attached by this code.
All of them are read-only tracers: execsnoop/tcpconnect/bpftrace tracepoints observe, they do not alter
or stall the traced process. No LSM hooks, no seccomp, no kill, no drops.
"""
import os
import shutil
import subprocess
import threading

CAP_PERFMON, CAP_BPF, CAP_SYS_ADMIN = 38, 39, 21
TOOLS = {"exec": "/usr/sbin/execsnoop-bpfcc", "net": "/usr/sbin/tcpconnect-bpfcc"}


def have_privileges():
    """(ok, reason). True if euid 0 or the effective capability set has CAP_BPF+CAP_PERFMON (or CAP_SYS_ADMIN)."""
    if os.geteuid() == 0:
        return True, "euid 0"
    try:
        with open("/proc/self/status") as fh:
            capeff = int(next(l for l in fh if l.startswith("CapEff:")).split()[1], 16)
    except (OSError, StopIteration, ValueError):
        return False, "cannot read CapEff"
    if capeff >> CAP_SYS_ADMIN & 1 or (capeff >> CAP_BPF & 1 and capeff >> CAP_PERFMON & 1):
        return True, "capabilities present"
    return False, "no root and no CAP_BPF+CAP_PERFMON (grant via the system unit, see systemd/)"


class ColumnParser:
    """bcc tools print a header line then whitespace columns; the last column takes the rest of the line."""

    def __init__(self):
        self.cols = None

    def feed(self, line):
        line = line.rstrip("\n")
        if not line.strip():
            return None
        if self.cols is None:
            self.cols = line.split()
            return None
        parts = line.split(None, len(self.cols) - 1)
        if len(parts) < len(self.cols):
            return None
        return dict(zip(self.cols, parts))


def exec_obs(row):
    try:
        cmd = row.get("ARGS") or row.get("PCOMM") or ""
        return {"pid": int(row["PID"]), "ppid": int(row["PPID"]) if row.get("PPID") else None,
                "uid": int(row["UID"]) if row.get("UID") else None, "comm": row.get("PCOMM") or cmd.split()[0],
                "cmdline": cmd, "src": "ebpf"}
    except (KeyError, ValueError, IndexError):
        return None


def net_obs(row):
    try:
        return {"pid": int(row["PID"]), "comm": row["COMM"], "ip": row["DADDR"], "port": int(row["DPORT"]),
                "family": int(row["IP"]), "src": "ebpf"}
    except (KeyError, ValueError):
        return None


def secret_obs(line):
    """bpftrace line: 'SECRETOPEN <pid> <comm> <path>' -> obs. Path only."""
    if not line.startswith("SECRETOPEN "):
        return None
    parts = line.rstrip("\n").split(" ", 3)
    if len(parts) < 4:
        return None
    try:
        return {"pid": int(parts[1]), "comm": parts[2], "path": parts[3], "op": "open", "src": "ebpf"}
    except ValueError:
        return None


def bpftrace_secret_script(prefixes, uid):
    """In-kernel prefix filter on openat/openat2 paths for ONE uid. Prints pid, comm, path (never contents)."""
    conds = " || ".join(f'strncmp($p, "{p}", {len(p)}) == 0' for p in prefixes) or "0"
    body = f'''{{ $p = str(args.filename); if ({conds}) {{ printf("SECRETOPEN %d %s %s\\n", pid, comm, $p); }} }}'''
    return (f"tracepoint:syscalls:sys_enter_openat /uid == {int(uid)}/ {body}\n"
            f"tracepoint:syscalls:sys_enter_openat2 /uid == {int(uid)}/ {body}\n")


class Runner:
    """Run one tracer subprocess, feed its stdout lines to a handler. start() reports why it could not run."""

    def __init__(self, argv, handler, env=None, name="ebpf"):
        self.argv, self.handler, self.name = argv, handler, name
        self.env = dict(os.environ, PYTHONUNBUFFERED="1", **(env or {}))
        self.proc, self.thread, self.lines = None, None, 0

    def start(self, settle_s=4.0):
        if not shutil.which(self.argv[0]) and not os.path.exists(self.argv[0]):
            return False, f"{self.argv[0]} not installed"
        try:
            self.proc = subprocess.Popen(self.argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=self.env)
        except OSError as exc:
            return False, str(exc)
        try:
            self.proc.wait(timeout=settle_s)                        # exits early when it cannot attach
        except subprocess.TimeoutExpired:
            self.thread = threading.Thread(target=self._pump, name=self.name, daemon=True)
            self.thread.start()
            return True, "attached"
        err = (self.proc.stdout.read() or "").strip().splitlines()
        return False, (err[-1][:160] if err else f"exited {self.proc.returncode}")

    def _pump(self):
        for line in self.proc.stdout:
            self.lines += 1
            try:
                self.handler(line)
            except Exception:  # noqa: BLE001
                pass

    def alive(self):
        return bool(self.proc and self.proc.poll() is None)

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()                                   # our own child tracer only
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
