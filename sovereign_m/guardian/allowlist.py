"""Outbound-connection allowlist (<guardian dir>/net-allow.yaml). Matching only; nothing is ever dropped.

  allow:
    - scope: loopback              # named ranges: loopback | local (private, link-local, ULA) | cgnat (shared 100.64/10)
    - cidr: <network>              # or: ip: <address>   or: host: <name> (resolved, cached)
                                   # or NO address at all, with comm and/or unit: any destination for that process
      ports: 443                   # optional: 443, or "80,443"; omitted = any port
      comm: <process name>         # optional: process name must equal this
      unit: <regex>                # optional: regex on the systemd unit
      note: why this is allowed
"""
import ipaddress
import re
import socket
import threading
import time
from pathlib import Path

from sovereign_m.modelguard import yaml_lite

STARTER = """# Guardian outbound allowlist. OBSERVE ONLY: a miss raises an alert, it never drops a connection.
# Entries: scope / cidr / ip / host (+ optional ports, comm, unit regex, note). Edit freely; reloaded on change.
# Add internet endpoints below as you review the misses in events.jsonl.
allow:
  - scope: loopback
    note: this machine
  - scope: local
    note: private LAN, link-local, ULA, container bridges
  - scope: cgnat
    note: shared address space (overlay networks)
"""

_CGNAT = ipaddress.IPv4Network(((100 << 24) | (64 << 16), 10))      # RFC 6598 shared address space, built numerically


def _in_scope(name, addr):
    if name == "loopback":
        return addr.is_loopback
    if name == "local":
        return addr.is_loopback or addr.is_link_local or (addr.is_private and not addr.is_unspecified and addr not in _CGNAT)
    if name == "cgnat":
        return addr.version == 4 and addr in _CGNAT
    return False


SCOPES = ("loopback", "local", "cgnat")


def _ports(v):
    if v is None:
        return None
    if isinstance(v, int):
        return {v}
    return {int(x) for x in re.findall(r"\d+", str(v))} or None


def _ip(text):
    ip = ipaddress.ip_address(str(text).strip())
    return ip.ipv4_mapped if getattr(ip, "ipv4_mapped", None) else ip


class AllowList:
    def __init__(self, path, resolver=None, now=time.monotonic):
        self.path, self.resolver, self.now = Path(path), resolver or self._resolve, now
        self.rules, self.mtime, self.errors = [], None, []
        self.host_ips, self.host_at = {}, {}
        self.lock = threading.Lock()
        self.reload(force=True)

    @staticmethod
    def _resolve(host):
        out = set()
        for fam, _, _, _, sa in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM):
            out.add(_ip(sa[0]))
        return out

    def ensure_starter(self):
        if not self.path.exists():
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(STARTER)
            self.reload(force=True)

    def reload(self, force=False):
        try:
            m = self.path.stat().st_mtime
        except OSError:
            with self.lock:
                self.rules, self.mtime, self.errors = [], None, [f"{self.path} missing: every connection is a miss"]
            return
        if not force and m == self.mtime:
            return
        rules, errors = [], []
        try:
            doc = yaml_lite.load_path(self.path) or {}
            for i, e in enumerate((doc.get("allow") if isinstance(doc, dict) else None) or []):
                if not isinstance(e, dict):
                    errors.append(f"entry {i}: not a mapping")
                    continue
                r = {"i": i, "note": str(e.get("note") or ""), "ports": _ports(e.get("ports")),
                     "comm": e.get("comm"), "unit": e.get("unit"), "net": None, "host": None, "scope": None}
                try:
                    if e.get("scope") is not None:
                        r["scope"] = str(e["scope"]).strip().lower()
                        if r["scope"] not in SCOPES:
                            raise ValueError(f"unknown scope {e['scope']!r} (use {', '.join(SCOPES)})")
                    elif e.get("cidr") is not None:
                        r["net"] = ipaddress.ip_network(str(e["cidr"]), strict=False)
                    elif e.get("ip") is not None:
                        r["net"] = ipaddress.ip_network(str(e["ip"]), strict=False)
                    elif e.get("host"):
                        r["host"] = str(e["host"]).strip().lower()
                    elif e.get("comm") or e.get("unit"):
                        r["any"] = True                                   # process-only rule: any destination
                    else:
                        raise ValueError("needs scope, cidr, ip, host, or comm/unit")
                    rules.append(r)
                except ValueError as exc:
                    errors.append(f"entry {i}: {exc}")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"parse error: {exc}")
        with self.lock:
            self.rules, self.mtime, self.errors = rules, m, errors

    def refresh_hosts(self, force=False):
        """Resolve host: entries (DNS lookups happen here, off the event path)."""
        for r in list(self.rules):
            h = r["host"]
            if not h:
                continue
            if force or self.now() - self.host_at.get(h, -1e18) > 600:
                try:
                    self.host_ips[h] = self.resolver(h)
                except Exception:  # noqa: BLE001
                    self.host_ips.setdefault(h, set())
                self.host_at[h] = self.now()

    def check(self, ip, port, comm=None, unit=None):
        """-> (verdict 'match'|'miss', note). Reloads the file when it changed."""
        self.reload()
        try:
            addr = _ip(ip)
        except ValueError:
            return "miss", "unparseable address"
        with self.lock:
            rules = list(self.rules)
        for r in rules:
            if r["ports"] is not None and port not in r["ports"]:
                continue
            if r["comm"] and comm != r["comm"]:
                continue
            if r["unit"] and not (unit and re.search(str(r["unit"]), unit)):
                continue
            if r.get("any"):
                return "match", r["note"] or f"process rule {r['comm'] or r['unit']}"
            if r.get("scope"):
                if _in_scope(r["scope"], addr):
                    return "match", r["note"] or r["scope"]
                continue
            if r["net"] is not None:
                if addr.version == r["net"].version and addr in r["net"]:
                    return "match", r["note"] or str(r["net"])
            elif r["host"] and addr in self.host_ips.get(r["host"], ()):
                return "match", r["note"] or r["host"]
        return "miss", ""
