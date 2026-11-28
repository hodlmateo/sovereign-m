"""Unprivileged collectors (tier 2). Read-only: /proc reads and inotify. No ptrace, no signals, no writes.

Honest limits: these SAMPLE. A process that lives less than one poll interval can be missed, an inotify
open has no pid (it is attributed by a /proc/*/fd scan and may stay 'unknown'), and only sockets/fds of
processes this user can read are attributed. The eBPF tier (ebpf.py) has none of these gaps; it needs
privileges this process does not have unless a unit grants CAP_BPF + CAP_PERFMON.
"""
import ctypes
import ctypes.util
import fnmatch
import ipaddress
import os
import select
import struct
import threading
import time

from sovereign_m.guardian.config import home_path

IN_OPEN = 0x00000020
IN_ISDIR = 0x40000000
_EVT = struct.Struct("iIII")
ESTABLISHED, SYN_SENT, LISTEN = "01", "02", "0A"


def _read(path):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return None


def proc_ids():
    try:
        return [int(n) for n in os.listdir("/proc") if n.isdigit()]
    except OSError:
        return []


def read_stat(pid):
    """-> (comm, ppid, starttime) or None. comm may contain spaces/parens, so split on the LAST ')'."""
    raw = _read(f"/proc/{pid}/stat")
    if not raw:
        return None
    s = raw.decode("utf-8", "replace")
    try:
        comm = s[s.index("(") + 1:s.rindex(")")]
        rest = s[s.rindex(")") + 2:].split()
        return comm, int(rest[1]), int(rest[19])
    except (ValueError, IndexError):
        return None


def read_cmdline(pid):
    raw = _read(f"/proc/{pid}/cmdline")
    if not raw:
        return ""
    return " ".join(p.decode("utf-8", "replace") for p in raw.split(b"\0") if p)


class _Loop(threading.Thread):
    def __init__(self, name, interval, stop, on_error):
        super().__init__(name=name, daemon=True)
        self.interval, self.stop_ev, self.on_error = interval, stop, on_error

    def run(self):
        while not self.stop_ev.is_set():
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001 - a collector bug must never take the guardian down
                self.on_error(self.name, exc)
            self.stop_ev.wait(self.interval)


class ProcExecCollector(_Loop):
    """New process, or a changed cmdline for an existing (pid, starttime) = an exec.

    Cheap by design: every tick lists /proc and reads only pids it has not seen; a full re-read of every
    process (to catch an in-place exec, e.g. `bash -c 'exec sleep'`) happens every `recheck_s`.
    """

    def __init__(self, on_obs, interval, stop, on_error, heartbeat=lambda: None, recheck_s=2.0):
        super().__init__("exec-procfs", interval, stop, on_error)
        self.on_obs, self.heartbeat, self.recheck_s = on_obs, heartbeat, recheck_s
        self.known, self.pids, self.primed, self.last_full = {}, set(), False, 0.0

    def _inspect(self, pid):
        st = read_stat(pid)
        if not st:
            return
        comm, ppid, start = st
        cmd = read_cmdline(pid)
        if not cmd:
            return                                                  # kernel thread / zombie
        key = (pid, start)
        if self.known.get(key) == cmd:
            return
        first = key not in self.known
        self.known[key] = cmd
        if not self.primed:
            return                                                  # first pass only records what already runs
        try:
            uid = os.stat(f"/proc/{pid}").st_uid
        except OSError:
            uid = None
        self.on_obs({"pid": pid, "ppid": ppid, "uid": uid, "comm": comm, "cmdline": cmd, "src": "procfs", "new_process": first})

    def tick(self):
        self.heartbeat()
        me = os.getpid()
        pids = set(proc_ids())
        pids.discard(me)
        now = time.monotonic()
        full = (now - self.last_full) >= self.recheck_s
        for pid in (pids if full else pids - self.pids):
            self._inspect(pid)
        self.pids = pids                                            # a vanished pid drops out, so a reused number is new again
        if full:
            self.last_full = now
            live = {k for k in self.known if k[0] in pids}
            for k in [k for k in self.known if k not in live]:
                del self.known[k]
            self.primed = True
        elif not self.primed:
            self.primed = True


def _addr(hexaddr, v6):
    if not v6:
        return str(ipaddress.IPv4Address(struct.pack("<I", int(hexaddr, 16))))
    words = [int(hexaddr[i:i + 8], 16) for i in range(0, 32, 8)]
    return str(ipaddress.IPv6Address(struct.pack("<4I", *words)))


def parse_proc_net(text, v6=False):
    """Yield (lip, lport, rip, rport, state, inode) from /proc/net/tcp[6] text."""
    for line in text.splitlines()[1:]:
        f = line.split()
        if len(f) < 10:
            continue
        try:
            lh, lp = f[1].split(":")
            rh, rp = f[2].split(":")
            yield _addr(lh, v6), int(lp, 16), _addr(rh, v6), int(rp, 16), f[3], int(f[9])
        except (ValueError, IndexError, ipaddress.AddressValueError):
            continue


def socket_owners():
    """inode -> (pid, comm) for sockets in fds this user can read."""
    out, me = {}, os.getpid()
    for pid in proc_ids():
        if pid == me:
            continue
        try:
            fds = os.listdir(f"/proc/{pid}/fd")
        except OSError:
            continue
        comm = None
        for fd in fds:
            try:
                t = os.readlink(f"/proc/{pid}/fd/{fd}")
            except OSError:
                continue
            if t.startswith("socket:["):
                if comm is None:
                    st = read_stat(pid)
                    comm = st[0] if st else "?"
                out[int(t[8:-1])] = (pid, comm)
    return out


class ProcNetCollector(_Loop):
    """Outbound TCP: ESTABLISHED/SYN_SENT sockets whose local port is not one we are listening on."""

    def __init__(self, on_obs, interval, stop, on_error, heartbeat=lambda: None, reader=None):
        super().__init__("net-procfs", interval, stop, on_error)
        self.on_obs, self.heartbeat, self.seen, self.owners = on_obs, heartbeat, {}, {}
        self.reader = reader or (lambda p: (_read(p) or b"").decode("utf-8", "replace"))
        self.primed = False

    def tick(self):
        self.heartbeat()
        rows = [(r, False) for r in parse_proc_net(self.reader("/proc/net/tcp"))] + \
               [(r, True) for r in parse_proc_net(self.reader("/proc/net/tcp6"), True)]
        listening = {r[1] for r, _ in rows if r[4] == LISTEN}
        live, fresh = set(), []
        for (lip, lport, rip, rport, state, inode), v6 in rows:
            if state not in (ESTABLISHED, SYN_SENT) or rport == 0 or lport in listening or inode == 0:
                continue
            live.add(inode)
            if inode not in self.seen:
                fresh.append((inode, rip, rport, v6))
        if fresh and any(i not in self.owners for i, *_ in fresh):
            self.owners = socket_owners()
        for inode, rip, rport, v6 in fresh:
            self.seen[inode] = time.monotonic()
            pid, comm = self.owners.get(inode, (None, "unknown"))
            self.on_obs({"pid": pid, "comm": comm, "ip": rip, "port": rport, "family": 6 if v6 else 4, "src": "procfs"})
        for i in [i for i in self.seen if i not in live]:
            del self.seen[i]


class SecretCollector(_Loop):
    """inotify IN_OPEN on the secret dirs (+ glob parents) and a /proc/*/fd scan for held-open handles.

    The guardian never opens, reads or stats-for-content any secret file; inotify and readlink only
    expose the PATH. Unattributable opens are reported with comm 'unknown'.
    """

    def __init__(self, on_obs, dirs, globs, scan_s, stop, on_error, heartbeat=lambda: None):
        super().__init__("secret-procfs", 0.2, stop, on_error)
        self.on_obs, self.heartbeat, self.scan_s = on_obs, heartbeat, scan_s
        self.dirs = [os.path.realpath(home_path(d)) for d in dirs]
        self.globs = [home_path(g) for g in globs]
        self.libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
        self.fd = self.libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), "inotify_init1 failed")
        self.wd, self.last_scan, self.last_sync, self.held = {}, 0.0, 0.0, set()
        self.sync_watches()

    def matches(self, path):
        for d in self.dirs:
            if path == d or path.startswith(d + os.sep):
                return True
        return any(fnmatch.fnmatchcase(path, g) for g in self.globs)

    def watch_targets(self):
        import glob
        out = set(d for d in self.dirs if os.path.isdir(d))
        for g in self.globs:
            for parent in glob.glob(os.path.dirname(g)):
                if os.path.isdir(parent):
                    out.add(os.path.realpath(parent))
        return out

    def sync_watches(self):
        for d in self.watch_targets():
            if d not in self.wd.values():
                w = self.libc.inotify_add_watch(self.fd, d.encode(), IN_OPEN)
                if w >= 0:
                    self.wd[w] = d
        self.last_sync = time.monotonic()

    def attribute(self, path):
        me = os.getpid()
        for pid in proc_ids():
            if pid == me:
                continue
            try:
                for fd in os.listdir(f"/proc/{pid}/fd"):
                    try:
                        if os.readlink(f"/proc/{pid}/fd/{fd}") == path:
                            st = read_stat(pid)
                            return pid, (st[0] if st else "unknown")
                    except OSError:
                        continue
            except OSError:
                continue
        return None, "unknown"

    def drain(self):
        r, _, _ = select.select([self.fd], [], [], 0)
        if not r:
            return
        try:
            buf = os.read(self.fd, 65536)
        except BlockingIOError:
            return
        i = 0
        while i + _EVT.size <= len(buf):
            wd, mask, _cookie, ln = _EVT.unpack_from(buf, i)
            name = buf[i + _EVT.size:i + _EVT.size + ln].split(b"\0", 1)[0].decode("utf-8", "replace")
            i += _EVT.size + ln
            base = self.wd.get(wd)
            if not base or not (mask & IN_OPEN):
                continue
            path = os.path.join(base, name) if name else base
            if not self.matches(path):
                continue
            pid, comm = self.attribute(path) if name and not (mask & IN_ISDIR) else (None, "unknown")
            self.on_obs({"path": path, "pid": pid, "comm": comm, "op": "dir_open" if (mask & IN_ISDIR or not name) else "open",
                         "src": "procfs-inotify"})

    def scan_held(self):
        me, now_held = os.getpid(), set()
        for pid in proc_ids():
            if pid == me:
                continue
            try:
                fds = os.listdir(f"/proc/{pid}/fd")
            except OSError:
                continue
            for fd in fds:
                try:
                    t = os.readlink(f"/proc/{pid}/fd/{fd}")
                except OSError:
                    continue
                if t.startswith("/") and self.matches(t):
                    key = (pid, t)
                    now_held.add(key)
                    if key not in self.held:
                        st = read_stat(pid)
                        self.on_obs({"path": t, "pid": pid, "comm": st[0] if st else "unknown", "op": "held_open",
                                     "src": "procfs-fdscan"})
        self.held = now_held

    def tick(self):
        self.heartbeat()
        self.drain()
        t = time.monotonic()
        if t - self.last_scan >= self.scan_s:
            self.last_scan = t
            self.scan_held()
        if t - self.last_sync >= 30:
            self.sync_watches()
