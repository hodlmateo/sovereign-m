"""Which systemd unit a pid belongs to (read from /proc/<pid>/cgroup; read-only)."""
import re

_ESC = re.compile(r"\\x([0-9a-fA-F]{2})")


def unit_from_cgroup(text):
    """Last .service/.scope component of a cgroup v2 path, systemd escapes decoded; else None."""
    for line in (text or "").splitlines():
        path = line.split(":", 2)[-1]
        for comp in reversed([c for c in path.split("/") if c]):
            if comp.endswith((".service", ".scope")):
                return _ESC.sub(lambda m: chr(int(m.group(1), 16)), comp)
    return None


def unit_of_pid(pid):
    try:
        with open(f"/proc/{int(pid)}/cgroup", "r", encoding="utf-8", errors="replace") as fh:
            return unit_from_cgroup(fh.read())
    except (OSError, ValueError):
        return None


def in_scope(unit, patterns):
    if not unit:
        return False
    return any(re.search(p, unit) for p in patterns)
