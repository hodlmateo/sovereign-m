"""python -m sovereign_m.guardian run [--duration S] [--procfs-only] [--no-http] | status | ebpf-check"""
import argparse
import json
import sys

from sovereign_m.guardian import config as cfgmod


def main(argv=None):
    ap = argparse.ArgumentParser(prog="guardian", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run the observe-only guardian")
    r.add_argument("--duration", type=float, default=None, help="stop after N seconds")
    r.add_argument("--procfs-only", action="store_true", help="never try eBPF")
    r.add_argument("--no-http", action="store_true")
    sub.add_parser("status", help="print status.json")
    sub.add_parser("ebpf-check", help="report whether the eBPF tier could run here (loads nothing)")
    a = ap.parse_args(argv)
    cfg = cfgmod.load()
    if a.cmd == "status":
        p = cfg["guard_dir"] / "status.json"
        print(p.read_text() if p.exists() else "no status.json yet")
        return 0
    if a.cmd == "ebpf-check":
        from sovereign_m.guardian import ebpf
        import os
        priv, why = ebpf.have_privileges()
        print(json.dumps({"privileged": priv, "reason": why, "tools": {k: os.path.exists(v) for k, v in ebpf.TOOLS.items()},
                          "bpftrace": bool(__import__("shutil").which("bpftrace")),
                          "perf_event_paranoid": open("/proc/sys/kernel/perf_event_paranoid").read().strip()}, indent=1))
        return 0
    from sovereign_m.guardian.daemon import Guardian
    Guardian(cfg, force_procfs=a.procfs_only, http=not a.no_http).run(a.duration)
    return 0


if __name__ == "__main__":
    sys.exit(main())
